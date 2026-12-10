"""Tests for the asset publisher and its CLI, against a fake Galaxy served
through httpx.MockTransport."""

import functools
import gzip
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import socket
import threading
import time
import zipfile
from email.parser import BytesParser
from email.policy import HTTP

import httpx
import pytest
import yaml
from pydantic import ValidationError

from app.models.assets import Producer, Subject, recipe_hash
from app.services import asset_publisher
from app.services.asset_catalog import AssetCatalog
from app.services.asset_galaxy import (
    PROBE_MAX_BYTES,
    AnonymousAccessError,
    AnonymousClient,
    GalaxyClient,
    GalaxyRequestError,
)
from app.services.asset_publisher import (
    STALE_LOCK_AGE,
    AlreadyPublished,
    AssetPublisher,
    DatasetError,
    GalaxyTimeout,
    InputError,
    InvocationFailed,
    OutputMismatch,
    PublishError,
    PublishInProgress,
    UnknownAssembly,
    workflow_tag,
)
from app.services.asset_registry import (
    ProducerRegistry,
    RegistryError,
    check_bundle,
    genome_inputs,
)
from app.services.asset_store import load_manifest, recipe_lock_path
from app.services.catalog_data import assembly_fasta_url
from scripts import publish_assets

GALAXY = "https://galaxy.test"
KEY = "not-a-real-key-0123456789"
# The username of the account KEY belongs to.
PUBLISHER = "publisher"
ACCESSION = "GCF_009858895.2"
# Another assembly in the catalog, whose genome isn't ACCESSION's.
OTHER_ACCESSION = "GCF_000001405.40"

GENOME = b">NC_045512.2\nATTAAAGGTTTATACCTTCC\n"
READS = b"@r1\nGAGTTTTATC\n+\nIIIIIIIIII\n"
OUTPUT_CONTENT = {
    "alignments": (b"BAM\x01 alignments", "bam"),
    "coverage": (b"bigwig coverage", "bigwig"),
    "mapping_stats": (b"NC_045512.2\t29903\t2000\t0\n", "tabular"),
}
INDEX = b"BAI\x01 index"
# Two jobs as Galaxy 26.2 writes them to an invocation export's
# jobs_attrs.txt (Job._serialize in lib/galaxy/model/__init__.py, plus the
# dataset mappings export_jobs adds in lib/galaxy/model/store/__init__.py).
EXPORTED_JOBS = [
    {
        "command_line": "minimap2 -a /galaxy/files/dataset_1.dat > /galaxy/jobs/1/out",
        "create_time": "2026-11-30T00:00:00",
        "encoded_id": "a1",
        "exit_code": 0,
        "galaxy_version": "26.2",
        "info": None,
        "job_messages": [
            {"desc": "Warning: Matched on [M::main] 0.1 sec", "error_level": 2}
        ],
        "job_stderr": "",
        "job_stdout": "running on node12 under /scratch/galaxy/1",
        "model_class": "Job",
        "object_store_id": "corral4",
        "object_store_id_overrides": {"output": "corral4-scratch"},
        "output_dataset_mapping": {"alignment_output": ["d3"]},
        "params": {
            "chromInfo": '"/galaxy/tool-data/shared/ucsc/chrom/?.len"',
            "fastq_input": {"analysis_type_selector": "sr"},
        },
        "state": "ok",
        "tool_id": "toolshed.g2.bx.psu.edu/repos/iuc/minimap2/minimap2/2.31+galaxy1",
        "tool_state": '{"fastq_input": {"analysis_type_selector": "sr"}}',
        "tool_stderr": "[M::main] Real time: 0.1 sec",
        "tool_stdout": "",
        "tool_version": "2.31+galaxy1",
        "traceback": None,
        "update_time": "2026-11-30T00:00:01",
    },
    {
        "command_line": "python /galaxy/tools/data_fetch.py --request /galaxy/jobs/2",
        "encoded_id": "a2",
        "job_messages": [],
        "job_stderr": "",
        "job_stdout": "",
        "model_class": "Job",
        "object_store_id": "corral4-scratch",
        "params": {"request_json": "{}"},
        "state": "ok",
        "tool_id": "__DATA_FETCH__",
        "tool_state": "{}",
        "tool_stderr": "",
        "tool_stdout": "",
        "tool_version": "0.1.0",
        "traceback": "Traceback (most recent call last): /galaxy/lib/galaxy/x.py",
    },
]
# What Galaxy writes to datasets_attrs.txt with include_files false: no
# file_name or extra_files_path (DatasetInstance._serialize, 26.2). A tool
# output's info has its job's stdout and stderr appended
# (lib/galaxy/jobs/__init__.py, 26.2).
EXPORTED_DATASETS = [
    {
        "blurb": "1 sequence",
        "encoded_id": "d3",
        "extension": "bam",
        "info": "[M::main] Real time: 0.1 sec; /scratch/galaxy/1",
        "name": "alignments",
        "peek": "BAM",
    },
    {"encoded_id": "d4", "extension": "bigwig", "info": None, "name": "coverage"},
]
# And to datasets_attrs.txt.provenance, for a dataset exported without its
# files; Galaxy's import reads both.
EXPORTED_PROVENANCE = [
    {"encoded_id": "d5", "extension": "fasta", "info": "uploaded", "name": "genome"}
]


def make_crate(jobs_attrs=None, datasets=None, provenance=None) -> bytes:
    """A Workflow Run RO-Crate zip shaped like Galaxy's: the export
    directory zipped whole, entries at the root, a directory entry for
    workflows/ (make_fast_zipfile in lib/galaxy/util/compression_utils.py,
    26.2). One entry is stored rather than deflated, to check each keeps
    its compression."""
    if jobs_attrs is None:
        jobs_attrs = json.dumps(EXPORTED_JOBS).encode()
    if datasets is None:
        datasets = json.dumps(EXPORTED_DATASETS).encode()
    if provenance is None:
        provenance = json.dumps(EXPORTED_PROVENANCE).encode()
    entries = [
        ("workflows/", b"", zipfile.ZIP_STORED),
        (
            "workflows/read-coverage.gxwf.yml",
            b"class: GalaxyWorkflow\n",
            zipfile.ZIP_STORED,
        ),
        ("datasets_attrs.txt", datasets, zipfile.ZIP_DEFLATED),
        ("datasets_attrs.txt.provenance", provenance, zipfile.ZIP_DEFLATED),
        ("jobs_attrs.txt", jobs_attrs, zipfile.ZIP_DEFLATED),
        ("ro-crate-metadata.json", b'{"@graph": []}', zipfile.ZIP_DEFLATED),
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as crate:
        for name, content, compression in entries:
            info = zipfile.ZipInfo(name, date_time=(2026, 11, 30, 12, 0, 0))
            info.compress_type = compression
            info.external_attr = (
                (0o40755 << 16 | 0x10) if name.endswith("/") else (0o100644 << 16)
            )
            crate.writestr(info, content)
    return buffer.getvalue()


def crate_entries(content: bytes):
    with zipfile.ZipFile(io.BytesIO(content)) as crate:
        return [
            (i.filename, i.compress_type, i.date_time, i.external_attr, crate.read(i))
            for i in crate.infolist()
        ]


CRATE = make_crate()


def _multipart(request: httpx.Request):
    """The form fields and files of a multipart request."""
    head = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
    message = BytesParser(policy=HTTP).parsebytes(head + request.read())
    fields, files = {}, {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if part.get_filename():
            files[name] = part.get_payload(decode=True)
        else:
            fields[name] = part.get_content()
    return fields, files


class Body(httpx.SyncByteStream):
    """A body streamed as from the network. httpx reads content= bodies
    eagerly, which leaves nothing for iter_raw."""

    def __init__(self, content: bytes):
        self.content = content

    def __iter__(self):
        yield self.content


class FakeGalaxy:
    """Just enough of Galaxy's API for the publisher, with knobs for each
    way a run can go wrong. Datasets start private, as on a Galaxy that
    doesn't make new datasets public, so publishing must open them up."""

    def __init__(self):
        self._ids = itertools.count(1)
        self.datasets = {}
        self.workflows = []
        self.invocations = {}
        self.collections = {}
        self.collection_contents = {}
        self.jobs = {}
        self.storage = {}
        self.requests = []
        self.invoke_payloads = []
        self.made_public = []
        self.history_names = []
        self.imported = []
        self.invoked_workflows = []
        # (kind, method, dataset id) for every file read and permission
        # change, in order.
        self.events = []
        # Knobs.
        self.invocation_state = "scheduled"
        self.job_states = ["ok", "ok", "ok"]
        # What a run makes: output label -> (content, extension).
        self.outputs = dict(OUTPUT_CONTENT)
        # How many /api/jobs polls see every job still running.
        self.jobs_running_for = 0
        # Whether the newest job is updated after the first page of a
        # listing is read, which moves it to the front of Galaxy's default
        # order (update_time, newest first).
        self.job_updated_while_paging = False
        self.job_polls = 0
        # The states of the jobs of a subworkflow step, which Galaxy runs as
        # an invocation of its own; None for a workflow with no subworkflow.
        self.subworkflow_job_states = None
        self.subworkflow_state = "scheduled"
        self.subinvocations = set()
        self.output_extensions = {}
        self.output_collections = {}
        self.missing_outputs = set()
        self.with_index = True
        self.index_content = INDEX
        self.forbidden = set()
        self.ignore_range = False
        self.crate_ready_after = 1
        self.extra_invocation_inputs = {}
        self.content_range = None
        self.head_length = None
        self.range_body = None
        self.empty_outputs = set()
        self.corrupt_crate_upload = False
        # What the RO-Crate export comes out as.
        self.crate = CRATE
        self.input_step_parameters = {}
        self.step_parameters = {}
        self.on_workflow_lookup = None
        # The account the key belongs to, which owns what it imports.
        self.username = PUBLISHER

    def new_id(self) -> str:
        return f"{next(self._ids):016x}"

    def add_dataset(
        self, content, extension, history_id, index=None, name="dataset", sources=()
    ) -> str:
        dataset_id = self.new_id()
        self.datasets[dataset_id] = {
            "auto_decompress": None,
            "content": content,
            "extension": extension,
            "hash_requested": False,
            "hashes": [],
            "history_id": history_id,
            "index": index,
            "name": name,
            "object_store_id": None,
            "public": False,
            # As Galaxy records them: one entry per URI the dataset was
            # fetched from, none for an uploaded file.
            "sources": [
                {"extra_files_path": None, "source_uri": uri, "transform": []}
                for uri in sources
            ],
            "state": "queued",
        }
        return dataset_id

    def output(self, label: str, history_id: str) -> str:
        content, extension = self.outputs[label]
        if label in self.empty_outputs:
            content = b""
        with_index = label == "alignments" and self.with_index
        index = self.index_content if with_index else None
        dataset_id = self.add_dataset(
            content, self.output_extensions.get(label, extension), history_id, index
        )
        self.datasets[dataset_id]["state"] = "ok"
        return dataset_id

    def show_dataset(self, dataset_id: str) -> dict:
        dataset = self.datasets[dataset_id]
        # Uploads become ok, and requested hashes appear, one poll later.
        if dataset["state"] == "queued":
            dataset["state"] = "ok"
        elif dataset["hash_requested"] and not any(
            "extra_files_path" not in h for h in dataset["hashes"]
        ):
            dataset["hashes"] = [
                *dataset["hashes"],
                {
                    "hash_function": "SHA-256",
                    "hash_value": hashlib.sha256(dataset["content"]).hexdigest(),
                },
            ]
        meta_files = []
        if dataset["index"] is not None:
            meta_files = [{"file_type": "bam_index", "download_url": "unused"}]
        return {
            "id": dataset_id,
            "extension": dataset["extension"],
            "file_size": len(dataset["content"]),
            "hashes": dataset["hashes"],
            "meta_files": meta_files,
            "name": dataset["name"],
            "sources": dataset["sources"],
            "state": dataset["state"],
        }

    def _archive_response(
        self, request: httpx.Request, dataset: dict, content: bytes
    ) -> httpx.Response:
        # Mirror Galaxy's Data.is_archive_download -> ZipstreamWrapper:
        # streaming zip archive with no Content-Length or 206 byte ranges.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(f"{dataset['name']}.{dataset['extension']}", content)
        headers = {"content-type": "application/x-zip-compressed"}
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        return httpx.Response(200, content=buf.getvalue(), headers=headers)

    def anonymous_file(self, request, dataset_id, content_of) -> httpx.Response:
        dataset = self.datasets.get(dataset_id)
        if dataset is None or not dataset["public"] or dataset_id in self.forbidden:
            return httpx.Response(403, json={"err_msg": "not accessible"})
        content = content_of(dataset)
        if (
            dataset["extension"] in {"html", "tool_markdown", "data_manager_json"}
            and request.url.params.get("to_ext") is not None
        ):
            return self._archive_response(request, dataset, content)
        if request.method == "HEAD":
            length = self.head_length or str(len(content))
            return httpx.Response(200, headers={"content-length": length})
        if request.headers.get("range") == "bytes=0-0" and not self.ignore_range:
            return httpx.Response(
                206,
                stream=Body(
                    content[:1] if self.range_body is None else self.range_body
                ),
                headers={
                    "content-length": "1",
                    "content-range": self.content_range or f"bytes 0-0/{len(content)}",
                },
            )
        return httpx.Response(200, content=content)

    def invoke(self, workflow_instance: str, payload: dict) -> dict:
        self.invoke_payloads.append(payload)
        history_id = payload["history_id"]
        invocation_id = self.new_id()
        outputs = {
            label: {"id": self.output(label, history_id), "src": "hda"}
            for label in self.outputs
            if label not in self.missing_outputs
        }
        output_collections = {}
        for label, ext in self.output_collections.items():
            hdca_id = self.new_id()
            col_id = self.new_id()
            ds_id = self.add_dataset(b"element", ext, history_id, name=label)
            self.datasets[ds_id]["state"] = "ok"
            self.collections[hdca_id] = {
                "id": hdca_id,
                "collection_id": col_id,
                "collection_type": "list",
                "name": label,
                "populated_state": "ok",
            }
            self.collection_contents[(hdca_id, col_id)] = [
                {
                    "id": self.new_id(),
                    "element_identifier": "elem1",
                    "element_type": "hda",
                    "object": {"id": ds_id, "state": "ok"},
                }
            ]
            output_collections[label] = {"id": hdca_id, "src": "hdca"}
        data_inputs = {}
        param_inputs = dict(self.input_step_parameters)
        combined = {**payload["inputs"], **self.extra_invocation_inputs}
        for n, (label, val) in enumerate(sorted(combined.items())):
            if isinstance(val, dict) and "id" in val:
                data_inputs[str(n)] = {
                    "id": val["id"],
                    "label": label,
                    "src": val.get("src", "hda"),
                }
            else:
                param_inputs[str(n)] = {
                    "label": label,
                    "parameter_value": val,
                }
        self.invocations[invocation_id] = {
            "history_id": history_id,
            "id": invocation_id,
            "inputs": data_inputs,
            "input_step_parameters": param_inputs,
            "messages": [],
            # What /request answers: the run's saved invocation request.
            "request": {
                "parameters": dict(self.step_parameters) or None,
                "preferred_outputs_object_store_id": payload.get(
                    "preferred_outputs_object_store_id"
                ),
            },
            "outputs": outputs,
            "output_collections": output_collections,
            "workflow_id": workflow_instance,
        }
        self.jobs[invocation_id] = [
            {"id": self.new_id(), "state": state} for state in self.job_states
        ]
        steps = [self.step(job_id=job["id"]) for job in self.jobs[invocation_id]]
        if self.subworkflow_job_states is not None:
            steps.append(
                self.step(subworkflow_invocation_id=self.subinvoke(history_id))
            )
        self.invocations[invocation_id]["steps"] = steps
        return self.invocations[invocation_id]

    def step(self, job_id=None, subworkflow_invocation_id=None) -> dict:
        """An invocation step as Galaxy shows it in an invocation
        (WorkflowInvocationStep's collection keys, plus its implicit
        collection jobs id; lib/galaxy/model/__init__.py, 26.2)."""
        return {
            "action": None,
            "id": self.new_id(),
            "implicit_collection_jobs_id": None,
            "job_id": job_id,
            "state": "scheduled",
            "subworkflow_invocation_id": subworkflow_invocation_id,
            "update_time": "2026-11-30T00:00:00",
            "workflow_step_id": self.new_id(),
        }

    def subinvoke(self, history_id: str) -> str:
        """The invocation Galaxy makes for a subworkflow step. Galaxy lists
        its jobs under its own id, not its parent's: /api/jobs matches an
        invocation's own steps only (lib/galaxy/managers/jobs.py, 26.2)."""
        invocation_id = self.new_id()
        self.subinvocations.add(invocation_id)
        self.jobs[invocation_id] = [
            {"id": self.new_id(), "state": state}
            for state in self.subworkflow_job_states
        ]
        self.invocations[invocation_id] = {
            "history_id": history_id,
            "id": invocation_id,
            "inputs": {},
            "input_step_parameters": {},
            "messages": [],
            "outputs": {},
            "request": {},
            "steps": [self.step(job_id=job["id"]) for job in self.jobs[invocation_id]],
            "workflow_id": self.new_id(),
        }
        return invocation_id

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.requests.append(str(request.url))

        match = re.fullmatch(r"/api/datasets/(\w+)/(display|metadata_file)", path)
        if match:
            dataset_id, kind = match.groups()
            if kind == "display":
                content_of = lambda d: d["content"]  # noqa: E731
            else:
                assert request.url.params["metadata_file"] == "bam_index"
                content_of = lambda d: d["index"]  # noqa: E731
            if request.headers.get("x-api-key") == KEY:
                # The owner can read a dataset whether it's public or not.
                self.events.append(("keyed", request.method, dataset_id))
                dataset = self.datasets[dataset_id]
                content = content_of(dataset)
                if (
                    kind == "display"
                    and dataset["extension"]
                    in {"html", "tool_markdown", "data_manager_json"}
                    and request.url.params.get("to_ext") is not None
                ):
                    return self._archive_response(request, dataset, content)
                return httpx.Response(200, content=content)
            self.events.append(("anonymous", request.method, dataset_id))
            return self.anonymous_file(request, dataset_id, content_of)

        if request.headers.get("x-api-key") != KEY:
            return httpx.Response(403, json={"err_msg": "needs a key"})

        if (method, path) == ("GET", "/api/users/current"):
            return httpx.Response(200, json={"id": "1", "username": self.username})
        if (method, path) == ("POST", "/api/histories"):
            self.history_names.append(json.loads(request.content)["name"])
            return httpx.Response(200, json={"id": self.new_id()})

        if (method, path) == ("POST", "/api/tools/fetch"):
            if request.headers["content-type"].startswith("multipart/form-data"):
                fields, files = _multipart(request)
                history_id = fields["history_id"]
                object_store_id = fields.get("preferred_object_store_id")
                element = json.loads(fields["targets"])[0]["elements"][0]
                content = files["files_0|file_data"]
                if element["ext"] == "zip" and self.corrupt_crate_upload:
                    content += b"!"
            else:
                body = json.loads(request.content)
                history_id = body["history_id"]
                object_store_id = body.get("preferred_object_store_id")
                element = body["targets"][0]["elements"][0]
                match_ds = re.fullmatch(
                    rf"{re.escape(GALAXY)}/api/datasets/(\w+)/display",
                    element["url"],
                )
                if match_ds and match_ds.group(1) in self.datasets:
                    content = self.datasets[match_ds.group(1)]["content"]
                else:
                    content = element["url"].encode()
            dataset_id = self.add_dataset(
                content,
                element["ext"],
                history_id,
                name=element["name"],
                sources=[element["url"]] if element["src"] == "url" else [],
            )
            self.datasets[dataset_id]["object_store_id"] = object_store_id
            self.datasets[dataset_id]["auto_decompress"] = element["auto_decompress"]
            return httpx.Response(200, json={"outputs": [{"id": dataset_id}]})

        match = re.fullmatch(r"/api/datasets/(\w+)(?:/(hash|permissions))?", path)
        if match:
            dataset_id, action = match.groups()
            if action == "hash":
                self.datasets[dataset_id]["hash_requested"] = True
                return httpx.Response(200, json={"id": "task"})
            if action == "permissions":
                assert json.loads(request.content) == {"action": "remove_restrictions"}
                self.datasets[dataset_id]["public"] = True
                self.made_public.append(dataset_id)
                self.events.append(("public", "PUT", dataset_id))
                return httpx.Response(200, json={})
            return httpx.Response(200, json=self.show_dataset(dataset_id))

        match = re.fullmatch(r"/api/histories/(\w+)/contents/dataset_collections", path)
        if match and method == "POST":
            history_id = match.group(1)
            body = json.loads(request.content)
            hdca_id = self.new_id()
            col_id = self.new_id()
            elements = []
            for elem in body["element_identifiers"]:
                src_ds = self.datasets[elem["id"]]
                # Mirror Galaxy's default copy_elements=True: new HDA id
                # sharing underlying dataset content and provenance sources.
                copied_id = self.add_dataset(
                    src_ds["content"],
                    src_ds["extension"],
                    history_id,
                    index=src_ds["index"],
                    name=src_ds["name"],
                    sources=[s["source_uri"] for s in src_ds["sources"]],
                )
                self.datasets[copied_id]["state"] = "ok"
                elements.append(
                    {
                        "id": self.new_id(),
                        "element_identifier": elem["name"],
                        "element_type": "hda",
                        "object": {"id": copied_id, "state": "ok"},
                    }
                )
            self.collections[hdca_id] = {
                "id": hdca_id,
                "collection_id": col_id,
                "collection_type": body["collection_type"],
                "name": body.get("name"),
                "populated_state": "ok",
            }
            self.collection_contents[(hdca_id, col_id)] = elements
            return httpx.Response(200, json=self.collections[hdca_id])

        if (method, path) == ("GET", "/api/workflows"):
            if self.on_workflow_lookup:
                self.on_workflow_lookup()
            return httpx.Response(200, json=self.workflows)
        if (method, path) == ("POST", "/api/workflows"):
            document = json.loads(request.content)["workflow"]
            stored = {"deleted": False, "id": self.new_id(), "tags": document["tags"]}
            stored["owner"] = self.username
            stored["instance"] = self.new_id()
            stored["versions"] = 1
            wf_inputs: dict = {}
            wf_steps: dict = {}
            raw_inputs = document.get("inputs") or {}
            items = (
                list(raw_inputs.items())
                if isinstance(raw_inputs, dict)
                else [
                    (
                        (e.get("label") or e.get("id")) if isinstance(e, dict) else e,
                        e if isinstance(e, dict) else {},
                    )
                    for e in raw_inputs
                ]
            )
            for idx, (label, spec) in enumerate(items):
                if isinstance(spec, dict):
                    label = spec.get("label") or label
                    raw_type = spec.get("type", "data")
                else:
                    raw_type = "data"
                step_info: dict = {"id": idx}
                if raw_type == "collection":
                    step_info["type"] = "data_collection_input"
                elif raw_type in {
                    "string",
                    "text",
                    "int",
                    "integer",
                    "boolean",
                    "float",
                }:
                    step_info["type"] = "parameter_input"
                    tool_inputs: dict = {
                        "parameter_type": {"string": "text", "int": "integer"}.get(
                            raw_type, raw_type
                        ),
                        "optional": (
                            bool(spec.get("optional", False))
                            if isinstance(spec, dict)
                            else False
                        ),
                    }
                    if isinstance(spec, dict) and "default" in spec:
                        tool_inputs["default"] = spec["default"]
                    step_info["tool_inputs"] = tool_inputs
                else:
                    step_info["type"] = "data_input"
                wf_inputs[str(idx)] = {"label": label, "value": "", "uuid": None}
                wf_steps[str(idx)] = step_info
            stored["inputs"] = wf_inputs
            stored["steps"] = wf_steps
            self.imported.append(document)
            self.workflows.append(stored)
            return httpx.Response(200, json=stored)
        match = re.fullmatch(r"/api/workflows/(\w+)/versions", path)
        if match:
            stored = next(w for w in self.workflows if w["id"] == match.group(1))
            return httpx.Response(
                200,
                json=[
                    {"steps": 5, "update_time": "", "version": n}
                    for n in range(stored["versions"])
                ],
            )
        match = re.fullmatch(r"/api/workflows/(\w+)", path)
        if match:
            if request.url.params.get("instance") == "true":
                for stored in self.workflows:
                    if stored["instance"] == match.group(1):
                        return httpx.Response(200, json=stored)
                return httpx.Response(404, json={"err_msg": "no such workflow"})
            for stored in self.workflows:
                if stored["id"] == match.group(1):
                    return httpx.Response(200, json=stored)
            return httpx.Response(404, json={"err_msg": "no such workflow"})
        match = re.fullmatch(r"/api/workflows/(\w+)/invocations", path)
        if match:
            stored = next(w for w in self.workflows if w["id"] == match.group(1))
            self.invoked_workflows.append(stored["id"])
            invocation = self.invoke(stored["instance"], json.loads(request.content))
            return httpx.Response(200, json=[invocation])

        match = re.fullmatch(
            r"/api/dataset_collections/(\w+)(?:/contents/(\w+))?", path
        )
        if match:
            hdca_id, parent_id = match.groups()
            if parent_id is None:
                entry = self.collections.get(hdca_id)
                if entry is None:
                    return httpx.Response(404, json={"err_msg": "no such collection"})
                payload = entry.pop(0) if isinstance(entry, list) else entry
                return httpx.Response(200, json=payload)
            entry = self.collection_contents.get((hdca_id, parent_id), [])
            elements = entry.pop(0) if entry and isinstance(entry[0], list) else entry
            offset = int(request.url.params.get("offset", 0))
            limit = int(request.url.params.get("limit", len(elements)))
            return httpx.Response(200, json=elements[offset : offset + limit])

        match = re.fullmatch(
            r"/api/invocations/(\w+)(?:/(prepare_store_download|request))?", path
        )
        if match:
            invocation_id, action = match.groups()
            if action == "request":
                return httpx.Response(
                    200, json=self.invocations[invocation_id]["request"]
                )
            if action:
                assert json.loads(request.content) == {
                    "include_files": False,
                    "model_store_format": "rocrate.zip",
                }
                storage_id = self.new_id()
                self.storage[storage_id] = 0
                return httpx.Response(200, json={"storage_request_id": storage_id})
            invocation = dict(self.invocations[invocation_id])
            del invocation["request"]
            invocation["state"] = (
                self.subworkflow_state
                if invocation_id in self.subinvocations
                else self.invocation_state
            )
            return httpx.Response(200, json=invocation)
        if (method, path) == ("GET", "/api/jobs"):
            invocation_id = request.url.params["invocation_id"]
            self.job_polls += 1
            jobs = self.jobs[invocation_id]
            if self.job_polls <= self.jobs_running_for:
                jobs = [{**job, "state": "running"} for job in jobs]
            offset = int(request.url.params["offset"])
            limit = int(request.url.params["limit"])
            if request.url.params.get("order_by") == "create_time":
                # Newest created first; creation times never change.
                jobs = jobs[::-1]
            elif self.job_updated_while_paging and offset > 0:
                jobs = [jobs[-1], *jobs[:-1]]
            # A pager stuck on one page would otherwise poll forever.
            assert self.job_polls < 100, "too many /api/jobs requests"
            return httpx.Response(200, json=jobs[offset : offset + limit])

        match = re.fullmatch(r"/api/short_term_storage/(\w+)(/ready)?", path)
        if match:
            storage_id, ready = match.groups()
            if ready:
                self.storage[storage_id] += 1
                return httpx.Response(
                    200, json=self.storage[storage_id] > self.crate_ready_after
                )
            return httpx.Response(200, content=self.crate)

        return httpx.Response(404, json={"err_msg": f"no route {method} {path}"})


@pytest.fixture
def galaxy():
    return FakeGalaxy()


def runs_like(galaxy: FakeGalaxy, producer: Producer) -> FakeGalaxy:
    """Make the fake's runs look like producer's: its declared outputs, and
    one ok job for each step of its workflow."""
    galaxy.outputs = {
        o.label: (f"the {o.role} of a run".encode(), o.datatype)
        for o in producer.outputs
    }
    path = asset_publisher.ASSETS_DIR / producer.workflow.file
    workflow_doc = yaml.safe_load(path.read_text())
    galaxy.job_states = ["ok"] * len(workflow_doc["steps"])
    declared_outputs = {o.label for o in producer.outputs}
    if producer.collection_inputs and isinstance(workflow_doc.get("outputs"), dict):
        galaxy.output_collections = {
            label: "data"
            for label in workflow_doc["outputs"]
            if label not in declared_outputs
        }
    return galaxy


@pytest.fixture
def producer():
    """The pilot producer, whose genome comes from the bundle's assembly."""
    return ProducerRegistry.load().get("read-coverage", 1)


@pytest.fixture
def unbound_producer(producer):
    """The pilot producer with its genome given by the operator."""
    data = producer.model_dump()
    data["inputs"] = [
        {**i, "source": "operator"} if i["label"] == "genome" else i
        for i in data["inputs"]
    ]
    return Producer.model_validate(data)


@pytest.fixture
def inputs(tmp_path):
    """What the pilot producer takes: the reads."""
    reads = tmp_path / "sars2_reads.fastqsanger"
    reads.write_bytes(READS)
    return {"reads": str(reads)}


@pytest.fixture
def uploaded_inputs(tmp_path, inputs):
    """What the unbound producer takes: a genome file too."""
    genome = tmp_path / "sars2.fasta"
    genome.write_bytes(GENOME)
    return {"genome": str(genome), **inputs}


@pytest.fixture
def bundles_dir(tmp_path):
    return tmp_path / "bundles"


CATALOG = frozenset({ACCESSION, OTHER_ACCESSION})


def make_publisher(galaxy, bundles_dir, base_url=GALAXY, **kwargs) -> AssetPublisher:
    client = GalaxyClient(base_url, KEY, transport=httpx.MockTransport(galaxy.handler))
    kwargs.setdefault("assemblies", CATALOG)
    kwargs.setdefault("gene_models", {})
    return AssetPublisher(
        client, bundles_dir=bundles_dir, poll_interval=0, sleep=lambda _: None, **kwargs
    )


def run_and_publish(publisher, producer, inputs, force=False, **kwargs):
    started = publisher.run(producer, ACCESSION, inputs, force=force, **kwargs)
    return publisher.publish(producer, ACCESSION, started.invocation_id, force=force)


def written(bundles_dir):
    return sorted(bundles_dir.rglob("*.json")) if bundles_dir.exists() else []


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# Happy path


def test_run_and_publish(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    result = publisher.publish(producer, ACCESSION, started.invocation_id)

    assert result.path == bundles_dir / ACCESSION / f"{started.bundle_id}.json"
    assert written(bundles_dir) == [result.path]
    manifest = load_manifest(result.path)
    check_bundle(manifest, producer)
    assert manifest == result.manifest
    assert manifest.bundle_id == started.bundle_id

    # The fake Galaxy's fetched datasets hold their URL.
    genome_url = assembly_fasta_url(ACCESSION).encode()
    assert manifest.recipe.inputs["genome"].sha256 == sha(genome_url)
    assert manifest.recipe.inputs["genome"].size == len(genome_url)
    assert manifest.recipe.inputs["reads"].sha256 == sha(READS)
    invocation = galaxy.invocations[started.invocation_id]
    assert manifest.galaxy.model_dump() == {
        "base_url": GALAXY,
        "history_id": started.history_id,
        "invocation_id": started.invocation_id,
        "workflow_id": invocation["workflow_id"],
    }

    files = {f.role: f for f in manifest.files}
    alignments = files["alignments"]
    dataset_id = invocation["outputs"]["alignments"]["id"]
    assert alignments.dataset_id == dataset_id
    assert alignments.url == f"{GALAXY}/api/datasets/{dataset_id}/display?to_ext=bam"
    assert (alignments.sha256, alignments.size) == (
        sha(OUTPUT_CONTENT["alignments"][0]),
        len(OUTPUT_CONTENT["alignments"][0]),
    )
    assert alignments.index.url == (
        f"{GALAXY}/api/datasets/{dataset_id}/metadata_file?metadata_file=bam_index"
    )
    assert (alignments.index.sha256, alignments.index.size) == (sha(INDEX), len(INDEX))
    assert files["mapping-stats"].datatype == "tabular"
    assert files["mapping-stats"].filename == "mapping-stats.tsv"

    crate = manifest.ro_crate
    assert (crate.role, crate.filename, crate.datatype) == (
        "ro-crate",
        "ro-crate.zip",
        "zip",
    )
    crate_dataset = galaxy.datasets[crate.dataset_id]
    content = crate_dataset["content"]
    assert (crate.sha256, crate.size) == (sha(content), len(content))
    assert crate_dataset["history_id"] == started.history_id
    assert crate_dataset["public"]
    for file in manifest.files:
        assert galaxy.datasets[file.dataset_id]["public"]


def test_run_invokes_by_label_in_a_named_history(galaxy, producer, inputs, bundles_dir):
    make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert galaxy.history_names == [f"BRC assets: read-coverage v1 {ACCESSION}"]
    [payload] = galaxy.invoke_payloads
    assert payload["inputs_by"] == "name"
    # Galaxy then refuses to invoke unless every pinned version is installed.
    assert payload["require_exact_tool_versions"] is True
    assert set(payload["inputs"]) == {"genome", "reads"}
    assert "preferred_intermediate_object_store_id" not in payload
    assert "preferred_outputs_object_store_id" not in payload


def test_run_passes_object_stores_through(galaxy, producer, inputs, bundles_dir):
    result = run_and_publish(
        make_publisher(galaxy, bundles_dir),
        producer,
        inputs,
        intermediate_object_store_id="scratch",
        outputs_object_store_id="permanent",
    )
    [payload] = galaxy.invoke_payloads
    assert payload["preferred_intermediate_object_store_id"] == "scratch"
    assert payload["preferred_outputs_object_store_id"] == "permanent"
    # The crate is published with the outputs, so it's stored with them.
    crate = galaxy.datasets[result.manifest.ro_crate.dataset_id]
    assert crate["object_store_id"] == "permanent"


def test_ro_crate_goes_to_the_default_store_without_one(
    galaxy, producer, inputs, bundles_dir
):
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    crate = galaxy.datasets[result.manifest.ro_crate.dataset_id]
    assert crate["object_store_id"] is None


def test_url_inputs_are_fetched_by_galaxy(galaxy, producer, inputs, bundles_dir):
    inputs["reads"] = "https://example.org/reads/sars2_reads.fastqsanger"
    started = make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert started.inputs["reads"].sha256 == sha(inputs["reads"].encode())


def test_workflow_is_imported_once_and_reused(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    publisher.run(producer, ACCESSION, inputs)
    publisher.run(producer, ACCESSION, inputs)
    assert len(galaxy.workflows) == 1
    assert galaxy.workflows[0]["tags"] == [workflow_tag(producer)]
    assert len(galaxy.invoke_payloads) == 2


def test_key_is_never_in_a_url(galaxy, producer, inputs, bundles_dir):
    run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert galaxy.requests
    assert not [url for url in galaxy.requests if KEY in url]


def test_publish_an_existing_invocation(galaxy, producer, inputs, bundles_dir):
    started = make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    # A fresh publisher, as `publish --invocation` would use: the digests
    # come from the invocation's inputs.
    result = make_publisher(galaxy, bundles_dir).publish(
        producer, ACCESSION, started.invocation_id
    )
    assert result.manifest.bundle_id == started.bundle_id
    assert result.manifest.recipe.inputs == started.inputs


def test_publish_refuses_another_workflows_invocation(
    galaxy, producer, inputs, bundles_dir
):
    started = make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    galaxy.workflows[0]["tags"] = []
    with pytest.raises(OutputMismatch, match="isn't tagged brc-asset-read-coverage-v1"):
        make_publisher(galaxy, bundles_dir).publish(
            producer, ACCESSION, started.invocation_id
        )
    assert written(bundles_dir) == []


def test_workflow_imported_from_the_hashed_file(galaxy, producer, inputs, bundles_dir):
    make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    [document] = galaxy.imported
    path = asset_publisher.ASSETS_DIR / producer.workflow.file
    assert document == {**yaml.safe_load(path.read_bytes()), "tags": document["tags"]}


def test_workflow_tag_and_import_share_one_read(
    galaxy, producer, inputs, bundles_dir, tmp_path
):
    """The file edited while Galaxy is asked for tagged workflows: what's
    imported is still what the tag hashes."""
    assets_dir = tmp_path / "assets"
    shutil.copytree(asset_publisher.ASSETS_DIR, assets_dir)
    path = assets_dir / producer.workflow.file
    original = path.read_bytes()

    def edit():
        path.write_bytes(original.replace(b"label: Read", b"label: Edited", 1))

    galaxy.on_workflow_lookup = edit
    publisher = make_publisher(galaxy, bundles_dir, assets_dir=assets_dir)
    publisher.run(producer, ACCESSION, inputs)
    [document] = galaxy.imported
    digest = hashlib.sha256(original).hexdigest()
    assert document["tags"] == [f"brc-asset-read-coverage-v1-{digest[:12]}"]
    assert document == {**yaml.safe_load(original), "tags": document["tags"]}
    assert path.read_bytes() != original


def test_edited_workflow_is_not_reused(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    publisher.run(producer, ACCESSION, inputs)
    # Edited in Galaxy: a second version, the tag kept.
    galaxy.workflows[0]["versions"] = 2
    publisher.run(producer, ACCESSION, inputs)
    assert len(galaxy.workflows) == 2
    assert galaxy.invoked_workflows == [
        galaxy.workflows[0]["id"],
        galaxy.workflows[1]["id"],
    ]


def test_workflow_from_an_older_file_is_not_reused(
    galaxy, producer, inputs, bundles_dir
):
    # Tagged before the tag carried the file's hash, or from another file.
    galaxy.workflows.append(
        {
            "deleted": False,
            "id": galaxy.new_id(),
            "instance": galaxy.new_id(),
            "owner": PUBLISHER,
            "tags": [f"brc-asset-{producer.id}-v{producer.version}"],
            "versions": 1,
        }
    )
    make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert len(galaxy.workflows) == 2
    assert galaxy.invoked_workflows == [galaxy.workflows[1]["id"]]


def test_workflow_lookup_leaves_out_shared_and_published_workflows(
    galaxy, producer, inputs, bundles_dir
):
    make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    # The import POSTs to the same path, without a search.
    lookups = [
        httpx.URL(url).params
        for url in galaxy.requests
        if httpx.URL(url).path == "/api/workflows" and "search" in httpx.URL(url).params
    ]
    assert lookups
    for params in lookups:
        assert params["show_shared"] == "false"
        assert params["show_published"] == "false"


@pytest.mark.parametrize("owner", ["someone-else", None])
def test_another_accounts_workflow_is_not_used(
    galaxy, producer, inputs, bundles_dir, owner
):
    # Tagged right and never edited, but shared with or published to the
    # publishing account (or with no owner said): Galaxy may list it even
    # when asked not to, so the owner is checked here too.
    foreign = {
        "deleted": False,
        "id": galaxy.new_id(),
        "instance": galaxy.new_id(),
        "tags": [workflow_tag(producer)],
        "update_time": "2999-01-01T00:00:00",
        "versions": 1,
    }
    if owner:
        foreign["owner"] = owner
    galaxy.workflows.append(foreign)
    make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert len(galaxy.workflows) == 2
    assert galaxy.invoked_workflows == [galaxy.workflows[1]["id"]]
    assert galaxy.workflows[1]["owner"] == PUBLISHER


@pytest.mark.parametrize("owner", ["someone-else", None])
def test_publish_refuses_another_accounts_workflows_invocation(
    galaxy, producer, inputs, bundles_dir, owner
):
    started = make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    if owner:
        galaxy.workflows[0]["owner"] = owner
    else:
        del galaxy.workflows[0]["owner"]
    with pytest.raises(OutputMismatch, match="isn't owned by publisher"):
        make_publisher(galaxy, bundles_dir).publish(
            producer, ACCESSION, started.invocation_id
        )
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_publisher_needs_to_know_its_account(galaxy, producer, inputs, bundles_dir):
    galaxy.username = None
    with pytest.raises(PublishError, match="publishing account's username"):
        make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert galaxy.invoke_payloads == []


def test_publish_refuses_an_edited_workflows_invocation(
    galaxy, producer, inputs, bundles_dir
):
    started = make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    galaxy.workflows[0]["versions"] = 2
    with pytest.raises(OutputMismatch, match="edited in Galaxy"):
        make_publisher(galaxy, bundles_dir).publish(
            producer, ACCESSION, started.invocation_id
        )
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


@pytest.mark.parametrize(
    "knob, value, message",
    [
        (
            "extra_invocation_inputs",
            {"optional_reads": {"id": "0" * 16, "src": "hda"}},
            "takes exactly genome, reads",
        ),
        (
            "input_step_parameters",
            {"0": {"label": "min_quality", "parameter_value": 20}},
            "input parameters min_quality",
        ),
        (
            "step_parameters",
            {"2": {"binSize": 50}},
            "tool parameters for steps 2",
        ),
    ],
)
def test_publish_refuses_inputs_beyond_the_producers(
    galaxy, producer, inputs, bundles_dir, knob, value, message
):
    setattr(galaxy, knob, value)
    started = make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    with pytest.raises(InputError, match=message):
        make_publisher(galaxy, bundles_dir).publish(
            producer, ACCESSION, started.invocation_id
        )
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_nothing_is_public_until_everything_else_checks_out(
    galaxy, producer, inputs, bundles_dir
):
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    manifest = result.manifest
    published = [f.dataset_id for f in [*manifest.files, manifest.ro_crate]]
    assert sorted(galaxy.made_public) == sorted(published)

    kinds = [kind for kind, _, _ in galaxy.events]
    first_public = kinds.index("public")
    # The index was hashed with the key, before anything was public...
    assert ("keyed", "GET", manifest.files[0].dataset_id) in galaxy.events[
        :first_public
    ]
    # ...and nothing was fetched anonymously until everything was.
    assert kinds[first_public : first_public + len(published)] == ["public"] * len(
        published
    )
    assert "anonymous" not in kinds[:first_public]
    assert set(kinds[first_public + len(published) :]) == {"anonymous"}
    # Every file and the index, by HEAD and ranged GET, with no key.
    probed = {(m, d) for kind, m, d in galaxy.events if kind == "anonymous"}
    assert probed == {(m, d) for d in published for m in ("HEAD", "GET")}
    anonymous_gets = [
        e for e in galaxy.events if e == ("anonymous", "GET", published[0])
    ]
    assert len(anonymous_gets) == 2  # the BAM and its index


def test_an_extra_files_hash_isnt_the_datasets(galaxy, producer, inputs, bundles_dir):
    """Galaxy can list a hash of one of a dataset's extra files beside (or
    instead of) the dataset's own; it mustn't be recorded as the file's."""
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    coverage = galaxy.invocations[started.invocation_id]["outputs"]["coverage"]
    galaxy.datasets[coverage["id"]]["hashes"] = [
        {
            "extra_files_path": "dataset_1_files/part.txt",
            "hash_function": "SHA-256",
            "hash_value": "0" * 64,
        }
    ]
    result = publisher.publish(producer, ACCESSION, started.invocation_id)
    [file] = [f for f in result.manifest.files if f.role == "coverage"]
    assert file.sha256 == sha(OUTPUT_CONTENT["coverage"][0])


# Failures: nothing is written


def test_completed_invocation_with_an_errored_job(
    galaxy, producer, inputs, bundles_dir
):
    galaxy.invocation_state = "completed"
    galaxy.job_states = ["ok", "error", "ok"]
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    with pytest.raises(InvocationFailed) as raised:
        publisher.publish(producer, ACCESSION, started.invocation_id)
    errored = galaxy.jobs[started.invocation_id][1]["id"]
    assert raised.value.job_ids == [errored]
    assert f"job {errored} is error" in str(raised.value)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_an_errored_job_in_a_subworkflow_fails_the_run(
    galaxy, producer, inputs, bundles_dir
):
    galaxy.invocation_state = "completed"
    galaxy.subworkflow_job_states = ["ok", "error"]
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    with pytest.raises(InvocationFailed) as raised:
        publisher.publish(producer, ACCESSION, started.invocation_id)
    [subinvocation] = galaxy.subinvocations
    errored = galaxy.jobs[subinvocation][1]["id"]
    assert raised.value.job_ids == [errored]
    assert f"job {errored} is error" in str(raised.value)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_a_subworkflows_jobs_are_waited_for(galaxy, producer, inputs, bundles_dir):
    galaxy.subworkflow_job_states = ["ok"]
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == [result.path]
    [subinvocation] = galaxy.subinvocations
    assert any(f"invocation_id={subinvocation}" in url for url in galaxy.requests)


def test_a_failed_subworkflow_invocation_fails_the_run(
    galaxy, producer, inputs, bundles_dir
):
    galaxy.subworkflow_job_states = ["ok"]
    galaxy.subworkflow_state = "failed"
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    [subinvocation] = galaxy.subinvocations
    with pytest.raises(InvocationFailed, match=f"{subinvocation} is failed"):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []


def test_wait_waits_for_a_subworkflow_to_be_scheduled(
    galaxy, producer, inputs, bundles_dir
):
    galaxy.subworkflow_job_states = ["ok"]
    galaxy.subworkflow_state = "ready"
    clock = itertools.count(0, 100)
    publisher = make_publisher(
        galaxy,
        bundles_dir,
        invocation_timeout=250,
        clock=functools.partial(next, clock),
    )
    started = publisher.run(producer, ACCESSION, inputs)
    with pytest.raises(GalaxyTimeout, match="250s"):
        publisher.wait(started.invocation_id)


def test_paused_jobs_fail_rather_than_wait(galaxy, producer, inputs, bundles_dir):
    galaxy.job_states = ["error", "paused", "paused"]
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    with pytest.raises(InvocationFailed) as raised:
        publisher.wait(started.invocation_id)
    assert len(raised.value.job_ids) == 3


def test_failed_invocation(galaxy, producer, inputs, bundles_dir):
    galaxy.invocation_state = "failed"
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    with pytest.raises(InvocationFailed, match="is failed"):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []


def test_wait_times_out(galaxy, producer, inputs, bundles_dir):
    galaxy.invocation_state = "ready"
    clock = itertools.count(0, 100)
    publisher = make_publisher(
        galaxy,
        bundles_dir,
        invocation_timeout=250,
        clock=functools.partial(next, clock),
    )
    started = publisher.run(producer, ACCESSION, inputs)
    with pytest.raises(GalaxyTimeout, match="250s"):
        publisher.wait(started.invocation_id)


def test_jobs_are_read_page_by_page(galaxy, producer, inputs, bundles_dir, monkeypatch):
    monkeypatch.setattr(asset_publisher, "JOBS_PAGE", 2)
    galaxy.job_states = ["ok", "ok", "error"]
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    errored = galaxy.jobs[started.invocation_id][2]["id"]
    with pytest.raises(InvocationFailed, match=f"job {errored} is error"):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []


def test_a_job_updated_mid_listing_is_still_read(
    galaxy, producer, inputs, bundles_dir, monkeypatch
):
    """Galaxy lists jobs by update_time unless asked otherwise, so a job
    updated between two pages could move to one already read."""
    monkeypatch.setattr(asset_publisher, "JOBS_PAGE", 2)
    galaxy.job_states = ["ok", "ok", "error"]
    galaxy.job_updated_while_paging = True
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    errored = galaxy.jobs[started.invocation_id][2]["id"]
    with pytest.raises(InvocationFailed, match=f"job {errored} is error"):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []


def test_wait_waits_for_running_jobs(galaxy, producer, inputs, bundles_dir):
    galaxy.jobs_running_for = 3
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == [result.path]
    assert galaxy.job_polls > galaxy.jobs_running_for


def test_wrong_extension(galaxy, producer, inputs, bundles_dir):
    galaxy.output_extensions["coverage"] = "bedgraph"
    with pytest.raises(OutputMismatch, match="is bedgraph, not bigwig"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []
    # Every output is checked before any is made public.
    assert galaxy.made_public == []


def test_missing_output_label(galaxy, producer, inputs, bundles_dir):
    galaxy.missing_outputs.add("mapping_stats")
    with pytest.raises(OutputMismatch, match="labelled mapping_stats"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_index_missing_from_meta_files(galaxy, producer, inputs, bundles_dir):
    galaxy.with_index = False
    with pytest.raises(OutputMismatch, match="no bam_index metadata file"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_a_csi_index_isnt_published_as_a_bai(galaxy, producer, inputs, bundles_dir):
    """Galaxy indexes a BAM with a reference over 2^29 - 1 bp as CSI and
    stores that as its bam_index too; under a .bai name, viewers would read
    it as BAI and fail. A CSI file is BGZF, so it starts gzip's way."""
    galaxy.index_content = b"\x1f\x8b\x08\x04 a csi index"
    with pytest.raises(OutputMismatch, match="alignments.bam.bai isn't a BAI"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_anonymous_access_refused(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    coverage = galaxy.invocations[started.invocation_id]["outputs"]["coverage"]["id"]
    galaxy.forbidden.add(coverage)
    with pytest.raises(AnonymousAccessError, match="-> 403"):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []
    # The probes come last, so by then every file was made public, and stays
    # so: permissions aren't rolled back.
    assert len(galaxy.made_public) == 4


def test_unreadable_content_length_is_a_publish_error(
    galaxy, producer, inputs, bundles_dir
):
    galaxy.head_length = "lots"
    with pytest.raises(AnonymousAccessError, match="Content-Length 'lots'"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []


def test_public_size_must_match_the_recorded_size(
    galaxy, producer, inputs, bundles_dir
):
    galaxy.head_length = "3"
    with pytest.raises(AnonymousAccessError, match="Content-Length '3'"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []


@pytest.mark.parametrize("body", [b"", b"xy"])
def test_ranged_probe_must_get_one_byte(galaxy, producer, inputs, bundles_dir, body):
    galaxy.range_body = body
    with pytest.raises(AnonymousAccessError, match=f"{len(body)} bytes"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []


def test_empty_output_is_published_without_a_range_probe(
    galaxy, producer, inputs, bundles_dir
):
    """There's no first byte of an empty file to ask for."""
    galaxy.empty_outputs = {"mapping_stats"}
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    [stats] = [f for f in result.manifest.files if f.role == "mapping-stats"]
    assert stats.size == 0
    probes = [e for e in galaxy.events if e[1:] == ("GET", stats.dataset_id)]
    assert probes == []


def test_range_requests_must_work(galaxy, producer, inputs, bundles_dir):
    galaxy.ignore_range = True
    with pytest.raises(AnonymousAccessError, match="-> 200, not 206"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []


def test_ro_crate_export_failing(galaxy, producer, inputs, bundles_dir):
    galaxy.crate_ready_after = 10**6
    clock = itertools.count(0, 100)
    publisher = make_publisher(
        galaxy, bundles_dir, export_timeout=250, clock=functools.partial(next, clock)
    )
    with pytest.raises(GalaxyTimeout, match="RO-Crate"):
        run_and_publish(publisher, producer, inputs)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


# Job fields that carry the command line, the job's output streams, a
# traceback or where Galaxy stored things.
JOB_INTERNALS = {
    "command_line",
    "job_messages",
    "job_stderr",
    "job_stdout",
    "object_store_id",
    "object_store_id_overrides",
    "tool_stderr",
    "tool_stdout",
    "traceback",
}


def test_ro_crate_is_published_without_job_internals(
    galaxy, producer, inputs, bundles_dir
):
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    crate = result.manifest.ro_crate
    published = galaxy.datasets[crate.dataset_id]["content"]

    exported, stripped = crate_entries(CRATE), crate_entries(published)
    # Same entries, in the same order, each stored the same way.
    assert [e[:4] for e in stripped] == [e[:4] for e in exported]
    rewritten = {
        "jobs_attrs.txt",
        "datasets_attrs.txt",
        "datasets_attrs.txt.provenance",
    }
    for before, after in zip(exported, stripped, strict=True):
        if before[0] not in rewritten:
            assert after[4] == before[4]
    content = dict((e[0], e[4]) for e in stripped)
    jobs = json.loads(content["jobs_attrs.txt"])
    assert jobs == [
        {key: value for key, value in job.items() if key not in JOB_INTERNALS}
        for job in EXPORTED_JOBS
    ]
    # Parameters stay, even one naming a server path.
    assert jobs[0]["params"] == EXPORTED_JOBS[0]["params"]
    assert jobs[0]["tool_state"] == EXPORTED_JOBS[0]["tool_state"]
    # A dataset's info, which carries its job's output, is blanked, not
    # dropped: Galaxy's import reads it as dataset_attrs["info"].
    for name, exported_datasets in [
        ("datasets_attrs.txt", EXPORTED_DATASETS),
        ("datasets_attrs.txt.provenance", EXPORTED_PROVENANCE),
    ]:
        assert json.loads(content[name]) == [
            {**dataset, "info": "" if dataset["info"] else dataset["info"]}
            for dataset in exported_datasets
        ]

    # The manifest records the stripped crate Galaxy has, not the export.
    assert (crate.sha256, crate.size) == (sha(published), len(published))
    assert crate.sha256 != sha(CRATE)


def test_a_crate_with_nothing_to_strip_keeps_its_bytes(
    galaxy, producer, inputs, bundles_dir
):
    jobs_attrs = b'[{"params": {}, "tool_id": "cat1"}]'
    datasets = b'[{"info": "", "name": "alignments"}]'
    galaxy.crate = make_crate(jobs_attrs, datasets, provenance=b"[]")
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    published = galaxy.datasets[result.manifest.ro_crate.dataset_id]["content"]
    assert crate_entries(published) == crate_entries(galaxy.crate)


@pytest.mark.parametrize(
    "crate, message",
    [
        pytest.param(b"PK\x03\x04 not really a zip", "isn't a zip", id="not-a-zip"),
        pytest.param(make_crate(b"[{not json"), "jobs_attrs.txt isn't", id="bad-json"),
        pytest.param(make_crate(b'{"jobs": []}'), "jobs_attrs.txt isn't", id="no-list"),
        pytest.param(make_crate(b'["a job"]'), "jobs_attrs.txt isn't", id="no-objects"),
        pytest.param(
            make_crate(datasets=b"{"), "datasets_attrs.txt isn't", id="bad-datasets"
        ),
    ],
)
def test_an_unreadable_crate_isnt_published(
    galaxy, producer, inputs, bundles_dir, crate, message
):
    galaxy.crate = crate
    with pytest.raises(DatasetError, match=message):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_ro_crate_changed_on_upload(galaxy, producer, inputs, bundles_dir):
    galaxy.corrupt_crate_upload = True
    with pytest.raises(DatasetError, match="RO-Crate changed on upload"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


# Already published


def test_already_published_is_refused(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    first = run_and_publish(publisher, producer, inputs)
    before = first.path.read_bytes()

    with pytest.raises(AlreadyPublished, match="--force") as raised:
        publisher.run(producer, ACCESSION, inputs)
    assert raised.value.path == first.path and not raised.value.same_run
    # Stopped after hashing the inputs, before invoking anything.
    assert len(galaxy.invoke_payloads) == 1
    assert first.path.read_bytes() == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_run_stops_when_it_cant_tell_whether_the_recipe_is_published(
    galaxy, producer, inputs, bundles_dir
):
    publisher = make_publisher(galaxy, bundles_dir)
    first = run_and_publish(publisher, producer, inputs)
    first.path.parent.chmod(0o300)
    try:
        with pytest.raises(PublishError, match="can't tell whether"):
            publisher.run(producer, ACCESSION, inputs)
    finally:
        first.path.parent.chmod(0o755)
    # Stopped before invoking anything, as for a recipe that is published.
    assert len(galaxy.invoke_payloads) == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_a_forced_publish_stops_when_it_cant_check_for_its_run(
    galaxy, producer, inputs, bundles_dir
):
    publisher = make_publisher(galaxy, bundles_dir)
    first = run_and_publish(publisher, producer, inputs)
    started = publisher.run(producer, ACCESSION, inputs, force=True)
    first.path.parent.chmod(0o300)
    try:
        with pytest.raises(PublishError, match="can't tell whether"):
            publisher.publish(producer, ACCESSION, started.invocation_id, force=True)
    finally:
        first.path.parent.chmod(0o755)


def test_publish_refuses_another_run_of_a_published_recipe(
    galaxy, producer, inputs, bundles_dir
):
    """The check publish repeats under the recipe lock, not run's early one:
    both runs start before either is published."""
    publisher = make_publisher(galaxy, bundles_dir)
    a = publisher.run(producer, ACCESSION, inputs)
    b = publisher.run(producer, ACCESSION, inputs)
    first = publisher.publish(producer, ACCESSION, a.invocation_id)
    published = list(galaxy.made_public)
    with pytest.raises(AlreadyPublished, match="--force") as raised:
        publisher.publish(producer, ACCESSION, b.invocation_id)
    assert raised.value.path == first.path and not raised.value.same_run
    assert written(bundles_dir) == [first.path]
    assert galaxy.made_public == published


@pytest.mark.parametrize("force", [False, True])
def test_a_run_is_never_published_twice(galaxy, producer, inputs, bundles_dir, force):
    publisher = make_publisher(galaxy, bundles_dir)
    first = run_and_publish(publisher, producer, inputs)
    before = first.path.read_bytes()
    with pytest.raises(AlreadyPublished, match="never published twice") as raised:
        publisher.publish(
            producer, ACCESSION, first.manifest.galaxy.invocation_id, force=force
        )
    assert raised.value.same_run
    assert written(bundles_dir) == [first.path]
    assert first.path.read_bytes() == before


def test_force_publishes_a_new_bundle_beside(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    first = run_and_publish(publisher, producer, inputs)
    before = first.path.read_bytes()
    second = run_and_publish(publisher, producer, inputs, force=True)

    assert second.manifest.recipe == first.manifest.recipe
    assert second.manifest.bundle_id != first.manifest.bundle_id
    assert second.manifest.galaxy.invocation_id != first.manifest.galaxy.invocation_id
    assert written(bundles_dir) == sorted([first.path, second.path])
    assert first.path.read_bytes() == before
    catalog = AssetCatalog.load(bundles_dir, strict=True)
    assert catalog.latest(ACCESSION, producer.id).bundle_id == (
        second.manifest.bundle_id
    )


def test_force_never_publishes_a_run_twice_under_another_galaxy_url(
    galaxy, producer, inputs, bundles_dir
):
    """The run hash covers the base URL as given, so the same Galaxy spelled
    another way gives the same invocation another bundle id. Force still
    refuses it: it publishes another run of a recipe, never the same one."""
    first = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    respelled = make_publisher(galaxy, bundles_dir, base_url="https://Galaxy.test")
    with pytest.raises(AlreadyPublished, match="never published twice") as raised:
        respelled.publish(
            producer, ACCESSION, first.manifest.galaxy.invocation_id, force=True
        )
    assert raised.value.path == first.path and raised.value.same_run
    assert written(bundles_dir) == [first.path]


def test_force_refuses_when_a_manifest_of_the_recipe_wont_load(
    galaxy, producer, inputs, bundles_dir
):
    """Force can't tell whether a manifest that won't load records the same
    invocation, so it refuses rather than risk publishing that run twice."""
    first = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    first.path.write_text("not a manifest", encoding="utf-8")
    respelled = make_publisher(galaxy, bundles_dir, base_url="https://Galaxy.test")
    with pytest.raises(PublishError, match="doesn't load"):
        respelled.publish(
            producer, ACCESSION, first.manifest.galaxy.invocation_id, force=True
        )
    assert written(bundles_dir) == [first.path]


def test_a_manifest_written_mid_publish_is_not_replaced(
    galaxy, producer, inputs, bundles_dir, monkeypatch
):
    """Another publisher of the same run getting there first, after the
    early check, still stops this one rather than being overwritten."""
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    real_check = asset_publisher.check_bundle

    def check_then_race(manifest, producer):
        real_check(manifest, producer)
        path = bundles_dir / ACCESSION / f"{manifest.bundle_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("the other publisher's")

    monkeypatch.setattr(asset_publisher, "check_bundle", check_then_race)
    with pytest.raises(AlreadyPublished, match="never published twice"):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    [path] = written(bundles_dir)
    assert path.read_text() == "the other publisher's"


# One recipe's publishes take turns


def locks(bundles_dir):
    return sorted(bundles_dir.rglob("*.lock")) if bundles_dir.exists() else []


def test_lock_is_gone_after_a_publish(galaxy, producer, inputs, bundles_dir):
    run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert locks(bundles_dir) == []


def test_lock_is_gone_after_a_failed_publish(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    galaxy.forbidden = set(galaxy.datasets)
    with pytest.raises(AnonymousAccessError):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert locks(bundles_dir) == []
    assert written(bundles_dir) == []


@pytest.mark.parametrize(
    "age, message",
    [
        (120, "is running: it took .* 2 minutes ago"),
        (STALE_LOCK_AGE, "most likely died"),
    ],
)
@pytest.mark.parametrize("force", [False, True])
def test_a_held_lock_is_refused(
    galaxy, producer, inputs, bundles_dir, age, message, force
):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    recipe = recipe_hash(producer.id, producer.version, started.inputs)
    lock = recipe_lock_path(
        bundles_dir, producer.id, producer.version, ACCESSION, recipe
    )
    lock.parent.mkdir(parents=True)
    lock.write_text("someone else's")
    then = time.time() - age - 1
    os.utime(lock, (then, then))

    with pytest.raises(PublishInProgress, match=message) as raised:
        publisher.publish(producer, ACCESSION, started.invocation_id, force=force)
    assert raised.value.path == lock
    # Refused before anything was made public, and the lock left alone.
    assert galaxy.made_public == []
    assert written(bundles_dir) == []
    assert lock.read_text() == "someone else's"


@pytest.mark.parametrize("force", [False, True])
def test_two_runs_of_a_recipe_cant_both_publish(
    galaxy, producer, inputs, bundles_dir, monkeypatch, force
):
    """A publisher of another run of the same recipe, arriving while the
    first is between its recipe check and its manifest, is refused rather
    than passing the same check."""
    publisher = make_publisher(galaxy, bundles_dir)
    first = publisher.run(producer, ACCESSION, inputs)
    second = publisher.run(producer, ACCESSION, inputs)
    real_check = asset_publisher.check_bundle
    raced = []

    def check_then_race(manifest, producer):
        real_check(manifest, producer)
        if raced:
            return
        # Marked before the second publish, which calls this hook too, so
        # that without the lock it fails as "did not raise", not by
        # recursing until the stack runs out.
        raced.append(None)
        with pytest.raises(PublishInProgress) as raised:
            publisher.publish(producer, ACCESSION, second.invocation_id, force=force)
        raced[0] = raised.value

    monkeypatch.setattr(asset_publisher, "check_bundle", check_then_race)
    result = publisher.publish(producer, ACCESSION, first.invocation_id)
    assert isinstance(raced[0], PublishInProgress)
    assert written(bundles_dir) == [result.path]
    assert locks(bundles_dir) == []


# Inputs


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda i: i.pop("reads"), "missing reads"),
        (lambda i: i.update(extra="x.fasta"), "unknown extra"),
        (lambda i: i.update(reads="/no/such/file.fastqsanger"), "neither a file"),
    ],
)
def test_bad_inputs_fail_before_galaxy(
    galaxy, producer, inputs, bundles_dir, change, message
):
    change(inputs)
    with pytest.raises(InputError, match=message):
        make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert galaxy.requests == []


# Input sources


def test_manifest_records_uploaded_files_by_name_only(
    galaxy, unbound_producer, uploaded_inputs, bundles_dir, tmp_path
):
    result = run_and_publish(
        make_publisher(galaxy, bundles_dir), unbound_producer, uploaded_inputs
    )
    recorded = result.manifest.recipe.inputs
    assert (recorded["genome"].source, recorded["reads"].source) == (
        "sars2.fasta",
        "sars2_reads.fastqsanger",
    )
    # Not even the directory the files were in.
    assert str(tmp_path) not in result.path.read_text()


def test_manifest_records_a_fetched_inputs_url(galaxy, producer, inputs, bundles_dir):
    inputs["reads"] = "https://example.org/reads/sars2_reads.fastqsanger"
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert result.manifest.recipe.inputs["reads"].source == inputs["reads"]


def test_manifest_records_the_assemblys_genome_url(
    galaxy, producer, inputs, bundles_dir
):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    assert started.inputs["genome"].source == assembly_fasta_url(ACCESSION)
    result = publisher.publish(producer, ACCESSION, started.invocation_id)
    assert result.manifest.recipe.inputs == started.inputs


def test_run_refuses_a_url_with_credentials(galaxy, producer, inputs, bundles_dir):
    inputs["reads"] = "https://user:secret@example.org/reads.fastqsanger"
    with pytest.raises(InputError, match="user name or password") as caught:
        make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert "secret" not in str(caught.value)
    assert galaxy.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/reads.fastqsanger?X-Amz-Signature=secret",
        "https://example.org/reads.fastqsanger?download=1&token=secret",
        "https://example.org/reads.fastqsanger#secret",
    ],
)
def test_run_refuses_a_url_with_a_query_or_fragment(
    galaxy, producer, inputs, bundles_dir, url
):
    # Galaxy's RO-Crate of the run records the URL it fetched, query and
    # all, and the crate is published with the bundle.
    inputs["reads"] = url
    with pytest.raises(InputError, match="query or a fragment") as caught:
        make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    assert "secret" not in str(caught.value)
    assert galaxy.requests == []


@pytest.mark.parametrize(
    "sources, message",
    [
        (
            ["https://example.org/a.fq", "https://example.org/b.fq"],
            "fetched from 2 places",
        ),
        (["https://user:secret@example.org/a.fq"], "source can't be recorded"),
        # Not recorded without its query either: the published RO-Crate
        # would still carry it.
        (["https://example.org/a.fq?token=secret"], "source can't be recorded"),
        (["https://example.org/a.fq#secret"], "source can't be recorded"),
    ],
)
def test_publish_refuses_a_source_it_cant_record(
    galaxy, producer, inputs, bundles_dir, sources, message
):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    invocation = galaxy.invocations[started.invocation_id]
    [reads_id] = [
        r["id"] for r in invocation["inputs"].values() if r["label"] == "reads"
    ]
    galaxy.datasets[reads_id]["sources"] = [
        {"extra_files_path": None, "source_uri": uri, "transform": []}
        for uri in sources
    ]
    with pytest.raises(InputError, match=message) as caught:
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert "secret" not in str(caught.value)
    assert written(bundles_dir) == []


def test_an_extra_files_source_isnt_the_datasets(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    invocation = galaxy.invocations[started.invocation_id]
    [reads_id] = [
        r["id"] for r in invocation["inputs"].values() if r["label"] == "reads"
    ]
    galaxy.datasets[reads_id]["sources"] = [
        {
            "extra_files_path": "x",
            "source_uri": "https://example.org/x",
            "transform": [],
        }
    ]
    result = publisher.publish(producer, ACCESSION, started.invocation_id)
    assert result.manifest.recipe.inputs["reads"].source == "sars2_reads.fastqsanger"


# Assembly binding


def test_genome_comes_from_the_assembly(galaxy, producer, inputs, bundles_dir):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    result = publisher.publish(producer, ACCESSION, started.invocation_id)

    invocation = galaxy.invocations[started.invocation_id]
    refs = {ref["label"]: ref["id"] for ref in invocation["inputs"].values()}
    genome = galaxy.datasets[refs["genome"]]
    url = assembly_fasta_url(ACCESSION)
    assert [s["source_uri"] for s in genome["sources"]] == [url]
    # The hub serves gzip; Galaxy unpacks it to the fasta the tools take.
    assert (genome["extension"], genome["auto_decompress"]) == ("fasta", True)
    # Nothing the operator gives is unpacked.
    assert galaxy.datasets[refs["reads"]]["auto_decompress"] is False
    assert result.manifest.recipe.inputs["genome"].sha256 == sha(url.encode())
    assert result.manifest.subject.assembly == ACCESSION


def test_run_refuses_the_assembly_genome_as_an_input(
    galaxy, producer, uploaded_inputs, bundles_dir
):
    with pytest.raises(InputError, match="genome .* fetched from the assembly"):
        make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, uploaded_inputs)
    assert galaxy.requests == []


@pytest.mark.parametrize("bound", [False, True])
def test_run_refuses_an_accession_not_in_the_catalog(
    galaxy, producer, unbound_producer, inputs, uploaded_inputs, bundles_dir, bound
):
    if not bound:
        producer, inputs = unbound_producer, uploaded_inputs
    with pytest.raises(UnknownAssembly, match="GCF_999999999.1 isn't an assembly"):
        make_publisher(galaxy, bundles_dir).run(producer, "GCF_999999999.1", inputs)
    assert galaxy.requests == []


def test_publish_refuses_an_accession_not_in_the_catalog(
    galaxy, producer, inputs, bundles_dir
):
    started = make_publisher(galaxy, bundles_dir).run(producer, ACCESSION, inputs)
    publisher = make_publisher(galaxy, bundles_dir, assemblies={OTHER_ACCESSION})
    with pytest.raises(UnknownAssembly):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []


def test_publish_refuses_another_assemblys_genome(
    galaxy, producer, inputs, bundles_dir
):
    # A run for one assembly published under another's accession: the
    # mistyped-accession case the binding is there to stop.
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, OTHER_ACCESSION, inputs)
    with pytest.raises(InputError, match=re.escape(assembly_fasta_url(ACCESSION))):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


def test_publish_refuses_an_uploaded_genome(
    galaxy, producer, unbound_producer, uploaded_inputs, bundles_dir
):
    started = make_publisher(galaxy, bundles_dir).run(
        unbound_producer, ACCESSION, uploaded_inputs
    )
    with pytest.raises(InputError, match="has it from an uploaded file"):
        make_publisher(galaxy, bundles_dir).publish(
            producer, ACCESSION, started.invocation_id
        )
    assert written(bundles_dir) == []


@pytest.mark.parametrize(
    "sources",
    [
        lambda url: [url, url],
        lambda url: [url + "?again"],
        lambda url: [url.replace("https://", "http://")],
    ],
)
def test_publish_wants_exactly_the_assembly_url(
    galaxy, producer, inputs, bundles_dir, sources
):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    invocation = galaxy.invocations[started.invocation_id]
    [genome_id] = [
        r["id"] for r in invocation["inputs"].values() if r["label"] == "genome"
    ]
    galaxy.datasets[genome_id]["sources"] = [
        {"extra_files_path": None, "source_uri": uri, "transform": []}
        for uri in sources(assembly_fasta_url(ACCESSION))
    ]
    with pytest.raises(InputError, match="should have been fetched from"):
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert written(bundles_dir) == []


@pytest.mark.parametrize(
    "uri",
    [
        "https://user:secret@example.org/genome.fa.gz",
        "https://example.org/genome.fa.gz?token=secret",
    ],
)
def test_a_genome_source_mismatch_doesnt_echo_credentials(
    galaxy, producer, inputs, bundles_dir, uri
):
    publisher = make_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, inputs)
    invocation = galaxy.invocations[started.invocation_id]
    [genome_id] = [
        r["id"] for r in invocation["inputs"].values() if r["label"] == "genome"
    ]
    galaxy.datasets[genome_id]["sources"] = [
        {"extra_files_path": None, "source_uri": uri, "transform": []}
    ]
    with pytest.raises(InputError, match="should have been fetched from") as caught:
        publisher.publish(producer, ACCESSION, started.invocation_id)
    assert "secret" not in str(caught.value)


def test_content_range_must_be_the_first_byte_of_the_file(
    galaxy, producer, inputs, bundles_dir
):
    galaxy.content_range = "bytes 0-0/*"
    with pytest.raises(AnonymousAccessError, match="Content-Range bytes 0-0/\\*"):
        run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert written(bundles_dir) == []


# The anonymous probe and credentials in URLs


class CountingStream(httpx.SyncByteStream):
    """A large body that records how much of it was read, and whether it
    was closed."""

    def __init__(self, chunks=10_000, chunk=b"x" * 65536):
        self.chunks = chunks
        self.chunk = chunk
        self.read = 0
        self.closed = False

    def __iter__(self):
        for _ in range(self.chunks):
            self.read += len(self.chunk)
            yield self.chunk

    def close(self):
        self.closed = True


@pytest.mark.parametrize("status", [200, 206])
def test_first_byte_probe_never_downloads_the_file(status):
    stream = CountingStream()

    def handler(request):
        assert request.headers["range"] == "bytes=0-0"
        headers = {"content-range": "bytes 0-0/655360000"} if status == 206 else {}
        return httpx.Response(status, headers=headers, stream=stream)

    with AnonymousClient(transport=httpx.MockTransport(handler)) as client:
        probe = client.first_byte(f"{GALAXY}/api/datasets/1/display")
    assert probe.status_code == status
    assert stream.closed
    if status == 200:
        # Not even one chunk: the status alone settles it.
        assert stream.read == 0 and probe.content == b""
    else:
        assert stream.read == len(stream.chunk)
        assert probe.content == b"x" * PROBE_MAX_BYTES
        assert probe.content_range == "bytes 0-0/655360000"


def test_first_byte_probe_is_bounded_in_time():
    stream = CountingStream(chunk=b"x")
    clock = itertools.chain([0.0], itertools.repeat(1000.0))

    def handler(request):
        return httpx.Response(
            206, headers={"content-range": "bytes 0-0/9"}, stream=stream
        )

    client = AnonymousClient(
        transport=httpx.MockTransport(handler),
        timeout=60,
        clock=functools.partial(next, clock),
    )
    with client, pytest.raises(AnonymousAccessError, match="longer than 60s"):
        client.first_byte(f"{GALAXY}/api/datasets/1/display")
    assert stream.read == 1 and stream.closed


def test_first_byte_probe_keeps_a_byte_that_arrived_at_the_deadline():
    clock = itertools.chain([0.0], itertools.repeat(1000.0))

    def handler(request):
        return httpx.Response(
            206,
            headers={"content-length": "1", "content-range": "bytes 0-0/9"},
            stream=Body(b"x"),
        )

    client = AnonymousClient(
        transport=httpx.MockTransport(handler),
        timeout=60,
        clock=functools.partial(next, clock),
    )
    with client:
        probe = client.first_byte(f"{GALAXY}/api/datasets/1/display")
    assert probe.content == b"x"


def test_first_byte_probe_reads_raw_bytes():
    """A body sent compressed despite Accept-Encoding: identity is counted
    as sent, not inflated."""
    raw = gzip.compress(b"x" * 1_000_000)

    def handler(request):
        return httpx.Response(
            206,
            headers={"content-encoding": "gzip", "content-range": "bytes 0-0/9"},
            stream=Body(raw),
        )

    with AnonymousClient(transport=httpx.MockTransport(handler)) as client:
        probe = client.first_byte(f"{GALAXY}/api/datasets/1/display")
    assert probe.content == raw[:PROBE_MAX_BYTES]


# In a StallingServer's parts: read the next request on the connection.
NEXT_REQUEST = None


class StallingServer:
    """A real socket server for one connection: reads a request, sends what
    it's given, in timed parts (reading another request at each
    NEXT_REQUEST), then holds the connection open without a word, as a
    stalled server does. MockTransport has no timeouts to test against."""

    def __init__(self, parts):
        self.parts = parts
        self.done = threading.Event()
        self._sock = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._sock.getsockname()[1]}/display"
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        conn, _ = self._sock.accept()
        with conn:
            conn.recv(65536)
            for part in self.parts:
                if part is NEXT_REQUEST:
                    conn.recv(65536)
                    continue
                delay, data = part
                time.sleep(delay)
                conn.sendall(data)
            self.done.wait(10)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self.done.set()
        self._thread.join()
        self._sock.close()


HEADERS_206 = (
    b"HTTP/1.1 206 Partial Content\r\n"
    b"Content-Range: bytes 0-0/9\r\n"
    b"Content-Length: 2\r\n\r\n"
)


@pytest.mark.parametrize(
    "parts",
    [
        # Headers, then nothing.
        [(0, HEADERS_206)],
        # A byte just before the deadline, then nothing: with one read
        # timeout for the whole body, the next read would wait a full
        # timeout more.
        [(0, HEADERS_206), (0.8, b"x")],
    ],
    ids=["after-headers", "after-a-byte"],
)
def test_first_byte_probe_deadline_holds_when_the_server_stalls(parts):
    with StallingServer(parts) as server, AnonymousClient(timeout=1.0) as client:
        started = time.monotonic()
        with pytest.raises(AnonymousAccessError, match="longer than 1s"):
            client.first_byte(server.url)
        elapsed = time.monotonic() - started
    assert elapsed < 1.5


def test_first_byte_probe_leaves_the_connection_as_it_found_it():
    """The clamp on reads is the probe's alone: a request reusing the
    connection after the probe's deadline reads with the client's own
    timeouts again."""
    ranged = (
        b"HTTP/1.1 206 Partial Content\r\n"
        b"Content-Range: bytes 0-0/9\r\n"
        b"Content-Length: 1\r\n\r\nx"
    )
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n"
    # The HEAD is answered 0.7s after it's sent, 0.5s after the probe:
    # past the probe's 1s deadline, within the HEAD's own 1s timeout.
    parts = [(0, ranged), NEXT_REQUEST, (0.7, head)]
    with StallingServer(parts) as server, AnonymousClient(timeout=1.0) as client:
        probe = client.first_byte(server.url)
        time.sleep(0.5)
        assert client.head(server.url).status_code == 200
    assert (probe.status_code, probe.content) == (206, b"x")


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@galaxy.test",
        "https://user@galaxy.test",
        "https://@galaxy.test",
        "https://galaxy.test\\@evil.test",
        "ftp://galaxy.test",
        "galaxy.test",
    ],
)
def test_galaxy_url_with_credentials_is_refused(galaxy, url):
    with pytest.raises(ValueError) as raised:
        GalaxyClient(url, KEY, transport=httpx.MockTransport(galaxy.handler))
    assert "secret" not in str(raised.value)
    assert galaxy.requests == []


def test_anonymous_client_wont_follow_a_redirect_to_credentials():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(
            302, headers={"location": "https://user:secret@galaxy.test/x"}
        )

    with AnonymousClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AnonymousAccessError, match="user name or password"):
            client.head(f"{GALAXY}/api/datasets/1/display")
    assert seen == [f"{GALAXY}/api/datasets/1/display"]


@pytest.mark.parametrize("method", ["head", "first_byte", "digest"])
def test_anonymous_redirect_loop_is_an_access_error(method):
    def handler(request):
        return httpx.Response(302, headers={"location": str(request.url)})

    with AnonymousClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AnonymousAccessError):
            getattr(client, method)(f"{GALAXY}/api/datasets/1/display")


def keyed_client(handler) -> GalaxyClient:
    return GalaxyClient(GALAXY, KEY, transport=httpx.MockTransport(handler))


def keyed_call(client: GalaxyClient, call: str):
    if call == "get":
        return client.get("/api/workflows")
    return client.download("/api/datasets/1/display")


# Somewhere a proxy might send the client instead, with credentials of its
# own that mustn't reach an error message.
REDIRECT_SECRET = "presigned-secret"
REDIRECT_TARGET = f"https://user:{REDIRECT_SECRET}@s3.test/x?sig={REDIRECT_SECRET}"


@pytest.mark.parametrize("call", ["get", "download"])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_keyed_client_treats_a_redirect_as_a_failure(call, status):
    def handler(request):
        return httpx.Response(
            status,
            headers={"location": REDIRECT_TARGET},
            content=f"<html>moved to {REDIRECT_TARGET}</html>".encode(),
        )

    with keyed_client(handler) as client:
        with pytest.raises(GalaxyRequestError) as raised:
            keyed_call(client, call)
    assert raised.value.status_code == status
    assert REDIRECT_SECRET not in str(raised.value)
    assert KEY not in str(raised.value)


def test_keyed_client_refuses_an_answer_that_isnt_json():
    def handler(request):
        return httpx.Response(200, content=b"<html>a login page</html>")

    with keyed_client(handler) as client:
        with pytest.raises(GalaxyRequestError, match="not JSON") as raised:
            client.get("/api/workflows")
    assert raised.value.status_code == 200
    assert "login page" not in str(raised.value)


@pytest.mark.parametrize("call", ["get", "download"])
def test_keyed_client_wraps_a_body_it_cant_decode(call):
    def handler(request):
        return httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            stream=Body(b"not gzip at all"),
        )

    with keyed_client(handler) as client:
        with pytest.raises(GalaxyRequestError) as raised:
            keyed_call(client, call)
    assert KEY not in str(raised.value)


def test_cli_refuses_galaxy_url_with_credentials(galaxy, monkeypatch, capsys):
    monkeypatch.setenv("GALAXY_URL", "https://user:secret@galaxy.test")
    monkeypatch.setenv("GALAXY_API_KEY", KEY)
    argv = ["publish", "--producer", "read-coverage", "--version", "1"]
    argv += ["--assembly", ACCESSION, "--invocation", "0" * 16]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    out = capsys.readouterr()
    assert "user name or password" in out.err
    assert "secret" not in out.out + out.err


# CLI


def test_parse_inputs():
    assert publish_assets.parse_inputs(["genome=a.fasta", "reads=https://x/y?z=1"]) == {
        "genome": "a.fasta",
        "reads": "https://x/y?z=1",
    }
    for bad in (["genome"], ["=a.fasta"], ["genome="], ["a=1", "a=2"]):
        with pytest.raises(ValueError):
            publish_assets.parse_inputs(bad)


def test_cli_needs_galaxy_env(monkeypatch, capsys):
    monkeypatch.delenv("GALAXY_URL", raising=False)
    monkeypatch.delenv("GALAXY_API_KEY", raising=False)
    argv = ["publish", "--producer", "read-coverage", "--version", "1"]
    argv += ["--assembly", ACCESSION, "--invocation", "0" * 16]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert "GALAXY_URL" in capsys.readouterr().err


@pytest.fixture
def cli_galaxy(galaxy, monkeypatch, tmp_path):
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    (catalog / "assemblies.json").write_text(
        json.dumps([{"accession": a} for a in sorted(CATALOG)])
    )
    monkeypatch.setenv("CATALOG_PATH", str(catalog))
    monkeypatch.setenv("GALAXY_URL", GALAXY + "/")
    monkeypatch.setenv("GALAXY_API_KEY", KEY)
    transport = httpx.MockTransport(galaxy.handler)
    monkeypatch.setattr(
        publish_assets,
        "GalaxyClient",
        functools.partial(GalaxyClient, transport=transport),
    )
    # No bundles_dir here: the CLI passes its own, which would win anyway.
    monkeypatch.setattr(
        publish_assets,
        "AssetPublisher",
        functools.partial(AssetPublisher, sleep=lambda _: None),
    )
    return galaxy


@pytest.mark.parametrize("command", ["run", "publish"])
def test_cli_bundles_dir_defaults_to_the_shipped_bundles(command):
    argv = [command, "--producer", "read-coverage", "--version", "1"]
    argv += ["--assembly", ACCESSION]
    if command == "publish":
        argv += ["--invocation", "0" * 16]
    args = publish_assets.build_parser().parse_args(argv)
    assert args.bundles_dir == publish_assets.BUNDLES_DIR


def test_cli_run(cli_galaxy, inputs, bundles_dir, capsys):
    argv = ["run", "--producer", "read-coverage", "--version", "1"]
    argv += ["--assembly", ACCESSION, "--poll-interval", "0"]
    argv += ["--bundles-dir", str(bundles_dir)]
    argv += [f"--input=reads={inputs['reads']}"]

    assert publish_assets.main(argv) == 0
    out = capsys.readouterr()
    [path] = written(bundles_dir)
    assert f"bundle:     {path.stem}" in out.out
    assert str(path) in out.out
    assert KEY not in out.out + out.err

    assert publish_assets.main(argv) == publish_assets.EXIT_ALREADY_PUBLISHED
    assert "already published" in capsys.readouterr().err


def test_cli_publish_writes_to_bundles_dir(
    cli_galaxy, producer, inputs, tmp_path, capsys
):
    started = make_publisher(cli_galaxy, tmp_path / "elsewhere").run(
        producer, ACCESSION, inputs
    )
    first, second = tmp_path / "first", tmp_path / "second"

    def publish(bundles_dir):
        argv = ["publish", "--producer", "read-coverage", "--version", "1"]
        argv += ["--assembly", ACCESSION, "--poll-interval", "0"]
        argv += ["--invocation", started.invocation_id]
        return publish_assets.main(argv + ["--bundles-dir", str(bundles_dir)])

    assert publish(first) == 0
    assert written(first) == [first / ACCESSION / f"{started.bundle_id}.json"]
    capsys.readouterr()
    # Already published is judged by the directory given, not another one.
    assert publish(first) == publish_assets.EXIT_ALREADY_PUBLISHED
    assert "already published" in capsys.readouterr().err
    assert publish(second) == 0
    assert [p.name for p in written(second)] == [f"{started.bundle_id}.json"]


def test_cli_refuses_an_accession_not_in_the_catalog(cli_galaxy, inputs, capsys):
    argv = ["run", "--producer", "read-coverage", "--version", "1"]
    argv += ["--assembly", "GCF_999999999.1", "--poll-interval", "0"]
    argv += [f"--input=reads={inputs['reads']}"]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert "isn't an assembly in the BRC catalog" in capsys.readouterr().err
    assert cli_galaxy.requests == []


def test_cli_run_refuses_a_url_with_a_query(cli_galaxy, bundles_dir, capsys):
    argv = ["run", "--producer", "read-coverage", "--version", "1"]
    argv += ["--assembly", ACCESSION, "--poll-interval", "0"]
    # Not the shipped bundles dir, should the refusal ever regress.
    argv += ["--bundles-dir", str(bundles_dir)]
    argv += ["--input=reads=https://example.org/reads.fastqsanger?token=secret"]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    err = capsys.readouterr().err
    assert "query or a fragment" in err
    assert "secret" not in err
    assert cli_galaxy.requests == []


def test_cli_needs_the_assembly_catalog(cli_galaxy, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("CATALOG_PATH", str(tmp_path / "no-catalog"))
    argv = ["publish", "--producer", "read-coverage", "--version", "1"]
    argv += ["--assembly", ACCESSION, "--invocation", "0" * 16]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert "set CATALOG_PATH" in capsys.readouterr().err
    assert cli_galaxy.requests == []


def test_cli_reads_the_repos_catalog_by_default(monkeypatch):
    monkeypatch.delenv("CATALOG_PATH", raising=False)
    assert "GCF_009858895.2" in publish_assets.catalog_assemblies()


# Comparing two assemblies

# A third assembly in the catalog, to compare with.
THIRD_ACCESSION = "GCA_900093555.2"
COMPARISON_CATALOG = CATALOG | {THIRD_ACCESSION}


@pytest.fixture
def comparison_producer(producer):
    """A comparison producer backed by genome-alignment's two-input workflow,
    producing the pilot outputs so the default fake Galaxy runs it."""
    data = producer.model_dump()
    data["workflow"] = {"file": "workflows/genome-alignment.gxwf.yml"}
    data["inputs"] = [
        {"label": "target", "datatype": "fasta", "source": "assembly_fasta"},
        {
            "label": "query",
            "datatype": "fasta",
            "source": "compared_assembly_fasta",
        },
    ]
    return Producer.model_validate(data)


@pytest.fixture
def alignment_producer():
    """The shipped producer that compares two assemblies."""
    return ProducerRegistry.load().get("genome-alignment", 1)


def compare_publisher(galaxy, bundles_dir, **kwargs):
    kwargs.setdefault("assemblies", COMPARISON_CATALOG)
    return make_publisher(galaxy, bundles_dir, **kwargs)


def input_dataset(galaxy, invocation_id, label):
    invocation = galaxy.invocations[invocation_id]
    [dataset_id] = [
        r["id"] for r in invocation["inputs"].values() if r["label"] == label
    ]
    return galaxy.datasets[dataset_id]


def test_genome_inputs_include_the_compared_genome(comparison_producer):
    subject = Subject(assembly=ACCESSION, compared_to=OTHER_ACCESSION)
    assert genome_inputs(comparison_producer, subject) == {
        "target": (ACCESSION, assembly_fasta_url(ACCESSION)),
        "query": (OTHER_ACCESSION, assembly_fasta_url(OTHER_ACCESSION)),
    }
    with pytest.raises(RegistryError, match="name the other assembly"):
        genome_inputs(comparison_producer, Subject(assembly=ACCESSION))


def test_run_and_publish_a_comparison(galaxy, comparison_producer, bundles_dir):
    publisher = compare_publisher(galaxy, bundles_dir)
    started = publisher.run(
        comparison_producer, ACCESSION, {}, compared_to=OTHER_ACCESSION
    )
    result = publisher.publish(
        comparison_producer,
        ACCESSION,
        started.invocation_id,
        compared_to=OTHER_ACCESSION,
    )

    assert galaxy.history_names == [
        f"BRC assets: read-coverage v1 {ACCESSION} vs {OTHER_ACCESSION}"
    ]
    for label, accession in [("target", ACCESSION), ("query", OTHER_ACCESSION)]:
        dataset = input_dataset(galaxy, started.invocation_id, label)
        url = assembly_fasta_url(accession)
        assert [s["source_uri"] for s in dataset["sources"]] == [url]
        assert (dataset["extension"], dataset["auto_decompress"]) == ("fasta", True)
        assert result.manifest.recipe.inputs[label].source == url

    manifest = result.manifest
    assert manifest.subject.assembly == ACCESSION
    assert manifest.subject.compared_to == OTHER_ACCESSION
    assert manifest.bundle_id == started.bundle_id
    # Filed under its assembly, and written with compared_to.
    assert written(bundles_dir) == [
        bundles_dir / ACCESSION / f"{started.bundle_id}.json"
    ]
    on_disk = json.loads(result.path.read_text())
    assert on_disk["subject"] == {
        "assembly": ACCESSION,
        "compared_to": OTHER_ACCESSION,
    }
    check_bundle(load_manifest(result.path), comparison_producer)


def test_run_and_publish_the_shipped_genome_alignment(
    galaxy, alignment_producer, bundles_dir
):
    producer = alignment_producer
    runs_like(galaxy, producer)
    publisher = compare_publisher(galaxy, bundles_dir)
    started = publisher.run(producer, ACCESSION, {}, compared_to=OTHER_ACCESSION)
    result = publisher.publish(
        producer, ACCESSION, started.invocation_id, compared_to=OTHER_ACCESSION
    )

    # Both genomes come from their assemblies, labelled the producer's way.
    for label, accession in [("target", ACCESSION), ("query", OTHER_ACCESSION)]:
        dataset = input_dataset(galaxy, started.invocation_id, label)
        url = assembly_fasta_url(accession)
        assert [s["source_uri"] for s in dataset["sources"]] == [url]
        assert result.manifest.recipe.inputs[label].source == url
    # One job, for the workflow's one minimap2 step.
    [job] = galaxy.jobs[started.invocation_id]
    assert job["state"] == "ok"
    # One PAF, with no index.
    [file] = result.manifest.files
    assert (file.role, file.filename, file.datatype, file.index) == (
        "alignment",
        "alignment.paf",
        "paf",
        None,
    )
    assert result.manifest.subject.compared_to == OTHER_ACCESSION
    assert result.path == bundles_dir / ACCESSION / f"{result.manifest.bundle_id}.json"
    check_bundle(load_manifest(result.path), producer)


def test_a_manifest_without_a_comparison_has_no_compared_to(
    galaxy, producer, inputs, bundles_dir
):
    result = run_and_publish(make_publisher(galaxy, bundles_dir), producer, inputs)
    assert json.loads(result.path.read_text())["subject"] == {"assembly": ACCESSION}


def test_each_comparison_is_its_own_recipe(galaxy, comparison_producer, bundles_dir):
    publisher = compare_publisher(galaxy, bundles_dir)
    bundles = []
    for compared_to in (OTHER_ACCESSION, THIRD_ACCESSION):
        started = publisher.run(
            comparison_producer, ACCESSION, {}, compared_to=compared_to
        )
        publisher.publish(
            comparison_producer,
            ACCESSION,
            started.invocation_id,
            compared_to=compared_to,
        )
        bundles.append(started.bundle_id)
    # No --force needed: comparing with another assembly is another recipe.
    assert len(set(bundles)) == 2
    assert len(written(bundles_dir)) == 2


@pytest.mark.parametrize("command", ["run", "publish"])
def test_a_comparison_needs_a_compared_assembly(
    galaxy, comparison_producer, bundles_dir, command
):
    publisher = compare_publisher(galaxy, bundles_dir)
    with pytest.raises(InputError, match="compares the assembly with another"):
        if command == "run":
            publisher.run(comparison_producer, ACCESSION, {})
        else:
            publisher.publish(comparison_producer, ACCESSION, "0" * 16)
    assert galaxy.requests == []


@pytest.mark.parametrize("command", ["run", "publish"])
def test_a_compared_assembly_is_refused_without_a_comparison(
    galaxy, producer, inputs, bundles_dir, command
):
    publisher = compare_publisher(galaxy, bundles_dir)
    with pytest.raises(InputError, match="doesn't compare assemblies"):
        if command == "run":
            publisher.run(producer, ACCESSION, inputs, compared_to=OTHER_ACCESSION)
        else:
            publisher.publish(
                producer, ACCESSION, "0" * 16, compared_to=OTHER_ACCESSION
            )
    assert galaxy.requests == []


@pytest.mark.parametrize("command", ["run", "publish"])
def test_an_assembly_isnt_compared_with_itself(
    galaxy, comparison_producer, bundles_dir, command
):
    publisher = compare_publisher(galaxy, bundles_dir)
    with pytest.raises(InputError, match="with itself"):
        if command == "run":
            publisher.run(comparison_producer, ACCESSION, {}, compared_to=ACCESSION)
        else:
            publisher.publish(
                comparison_producer, ACCESSION, "0" * 16, compared_to=ACCESSION
            )
    assert galaxy.requests == []


@pytest.mark.parametrize("command", ["run", "publish"])
def test_a_compared_value_that_isnt_an_accession_fails_validation(
    galaxy, comparison_producer, bundles_dir, command
):
    # The CLI types --compare-to as an accession, so anything
    # else reaching the publisher is a caller's bug, not a catalog miss.
    publisher = compare_publisher(galaxy, bundles_dir)
    with pytest.raises(ValidationError):
        if command == "run":
            publisher.run(comparison_producer, ACCESSION, {}, compared_to="nope")
        else:
            publisher.publish(
                comparison_producer, ACCESSION, "0" * 16, compared_to="nope"
            )
    assert galaxy.requests == []


@pytest.mark.parametrize("command", ["run", "publish"])
def test_the_compared_assembly_must_be_in_the_catalog(
    galaxy, comparison_producer, bundles_dir, command
):
    publisher = compare_publisher(galaxy, bundles_dir)
    with pytest.raises(UnknownAssembly, match="GCF_999999999.1 isn't an assembly"):
        if command == "run":
            publisher.run(
                comparison_producer, ACCESSION, {}, compared_to="GCF_999999999.1"
            )
        else:
            publisher.publish(
                comparison_producer,
                ACCESSION,
                "0" * 16,
                compared_to="GCF_999999999.1",
            )
    assert galaxy.requests == []


def test_run_refuses_the_compared_genome_as_an_input(
    galaxy, comparison_producer, tmp_path, bundles_dir
):
    genome = tmp_path / "other.fasta"
    genome.write_bytes(GENOME)
    with pytest.raises(
        InputError, match=f"query .* {OTHER_ACCESSION}'s genome, the assembly compared"
    ):
        compare_publisher(galaxy, bundles_dir).run(
            comparison_producer,
            ACCESSION,
            {"query": str(genome)},
            compared_to=OTHER_ACCESSION,
        )
    assert galaxy.requests == []


@pytest.mark.parametrize(
    "assembly, compared_to",
    [
        # Compared with another assembly than the one it ran on.
        (ACCESSION, THIRD_ACCESSION),
        # The two genomes swapped.
        (OTHER_ACCESSION, ACCESSION),
    ],
)
def test_publish_checks_the_compared_genomes_source(
    galaxy, comparison_producer, bundles_dir, assembly, compared_to
):
    publisher = compare_publisher(galaxy, bundles_dir)
    started = publisher.run(
        comparison_producer, ACCESSION, {}, compared_to=OTHER_ACCESSION
    )
    with pytest.raises(InputError, match="should have been fetched from"):
        publisher.publish(
            comparison_producer,
            assembly,
            started.invocation_id,
            compared_to=compared_to,
        )
    assert written(bundles_dir) == []
    assert galaxy.made_public == []


@pytest.mark.parametrize("label", ["target", "query"])
@pytest.mark.parametrize(
    "uri",
    [
        "https://user:secret@example.org/genome.fa.gz",
        "https://example.org/genome.fa.gz?token=secret",
    ],
)
def test_a_compared_genome_source_mismatch_doesnt_echo_credentials(
    galaxy, comparison_producer, bundles_dir, label, uri
):
    publisher = compare_publisher(galaxy, bundles_dir)
    started = publisher.run(
        comparison_producer, ACCESSION, {}, compared_to=OTHER_ACCESSION
    )
    invocation = galaxy.invocations[started.invocation_id]
    [dataset_id] = [
        r["id"] for r in invocation["inputs"].values() if r["label"] == label
    ]
    galaxy.datasets[dataset_id]["sources"] = [
        {"extra_files_path": None, "source_uri": uri, "transform": []}
    ]
    with pytest.raises(InputError, match="should have been fetched from") as caught:
        publisher.publish(
            comparison_producer,
            ACCESSION,
            started.invocation_id,
            compared_to=OTHER_ACCESSION,
        )
    assert "secret" not in str(caught.value)


def test_publish_refuses_an_uploaded_compared_genome(
    galaxy, comparison_producer, tmp_path, bundles_dir
):
    genome = tmp_path / "other.fasta"
    genome.write_bytes(GENOME)
    operator = comparison_producer.model_dump()
    operator["inputs"][1]["source"] = "operator"
    started = compare_publisher(galaxy, bundles_dir).run(
        Producer.model_validate(operator), ACCESSION, {"query": str(genome)}
    )
    with pytest.raises(InputError, match="has it from an uploaded file"):
        compare_publisher(galaxy, bundles_dir).publish(
            comparison_producer,
            ACCESSION,
            started.invocation_id,
            compared_to=OTHER_ACCESSION,
        )
    assert written(bundles_dir) == []


@pytest.fixture
def cli_comparison(cli_galaxy, alignment_producer, tmp_path):
    catalog = tmp_path / "catalog"
    (catalog / "assemblies.json").write_text(
        json.dumps([{"accession": a} for a in sorted(COMPARISON_CATALOG)])
    )
    return runs_like(cli_galaxy, alignment_producer)


def cli_argv(command, bundles_dir, *extra, producer="genome-alignment"):
    argv = [command, "--producer", producer, "--version", "1"]
    argv += ["--assembly", ACCESSION, "--poll-interval", "0"]
    return argv + ["--bundles-dir", str(bundles_dir), *extra]


def test_cli_run_a_comparison(cli_comparison, bundles_dir, capsys):
    argv = cli_argv("run", bundles_dir, "--compare-to", OTHER_ACCESSION)
    assert publish_assets.main(argv) == 0
    [path] = written(bundles_dir)
    assert load_manifest(path).subject.compared_to == OTHER_ACCESSION
    assert f"compared:   {ACCESSION} vs {OTHER_ACCESSION}" in capsys.readouterr().out


def test_cli_publish_a_comparison(
    cli_comparison, alignment_producer, tmp_path, bundles_dir
):
    started = compare_publisher(cli_comparison, tmp_path / "elsewhere").run(
        alignment_producer, ACCESSION, {}, compared_to=OTHER_ACCESSION
    )
    argv = cli_argv("publish", bundles_dir, "--invocation", started.invocation_id)
    assert publish_assets.main(argv + ["--compare-to", OTHER_ACCESSION]) == 0
    assert [p.stem for p in written(bundles_dir)] == [started.bundle_id]


@pytest.mark.parametrize(
    "extra, message",
    [
        ([], "compares the assembly with another"),
        (["--compare-to", ACCESSION], "with itself"),
        (["--compare-to", "GCF_999999999.1"], "isn't an assembly in the BRC catalog"),
    ],
)
def test_cli_checks_the_compared_assembly(
    cli_comparison, bundles_dir, capsys, extra, message
):
    argv = cli_argv("run", bundles_dir, *extra)
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert message in capsys.readouterr().err
    assert cli_comparison.requests == []


def test_cli_refuses_compare_to_without_a_comparison(
    cli_galaxy, inputs, bundles_dir, capsys
):
    argv = cli_argv(
        "run",
        bundles_dir,
        f"--input=reads={inputs['reads']}",
        producer="read-coverage",
    )
    argv += ["--compare-to", OTHER_ACCESSION]
    assert publish_assets.main(argv) == publish_assets.EXIT_FAILED
    assert "doesn't compare assemblies" in capsys.readouterr().err
    assert cli_galaxy.requests == []


def test_cli_compare_to_must_be_an_accession(capsys):
    with pytest.raises(SystemExit):
        publish_assets.build_parser().parse_args(
            ["run", "--producer", "p", "--version", "1", "--assembly", ACCESSION]
            + ["--compare-to", "not-an-accession"]
        )
    assert "not an assembly accession" in capsys.readouterr().err


# Galaxy 26.x AssetPublisher.wait() completion & output collection checks


def _add_wait_invocation(
    galaxy: FakeGalaxy,
    invocation_id: str,
    job_states: list[str],
    *,
    state: str = "completed",
    outputs: dict | None = None,
    output_collections: dict | None = None,
    subworkflow_job_states: list[str] | None = None,
    subworkflow_state: str = "completed",
) -> None:
    steps = []
    jobs = [{"id": galaxy.new_id(), "state": s} for s in job_states]
    galaxy.jobs[invocation_id] = jobs
    steps.extend(galaxy.step(job_id=j["id"]) for j in jobs)
    if subworkflow_job_states is not None:
        sub_id = galaxy.new_id()
        galaxy.subinvocations.add(sub_id)
        sub_jobs = [{"id": galaxy.new_id(), "state": s} for s in subworkflow_job_states]
        galaxy.jobs[sub_id] = sub_jobs
        galaxy.invocations[sub_id] = {
            "id": sub_id,
            "state": subworkflow_state,
            "steps": [galaxy.step(job_id=j["id"]) for j in sub_jobs],
            "outputs": {},
            "request": {},
        }
        galaxy.subworkflow_state = subworkflow_state
        steps.append(galaxy.step(subworkflow_invocation_id=sub_id))
    galaxy.invocation_state = state
    galaxy.invocations[invocation_id] = {
        "id": invocation_id,
        "state": state,
        "steps": steps,
        "outputs": outputs or {},
        "output_collections": output_collections or {},
        "request": {},
    }


def test_wait_fails_fast_on_paused_job_while_sibling_still_running(galaxy, bundles_dir):
    _add_wait_invocation(galaxy, "inv1", ["running", "paused"], state="scheduled")
    paused_id = galaxy.jobs["inv1"][1]["id"]
    pub = make_publisher(galaxy, bundles_dir)
    with pytest.raises(
        InvocationFailed, match=f"job {paused_id} is paused"
    ) as exc_info:
        pub.wait("inv1")
    assert exc_info.value.job_ids == [paused_id]
    assert galaxy.job_polls == 1


def test_wait_accepts_completed_state_and_skipped_conditional_job(galaxy, bundles_dir):
    ds_id = galaxy.add_dataset(b"out", "txt", "h1")
    galaxy.datasets[ds_id]["state"] = "ok"
    _add_wait_invocation(
        galaxy,
        "inv1",
        ["ok", "skipped"],
        state="completed",
        outputs={"out": {"id": ds_id, "src": "hda"}},
    )
    pub = make_publisher(galaxy, bundles_dir)
    inv = pub.wait("inv1")
    assert inv["state"] == "completed"


def test_wait_checks_output_collections_and_leaf_datasets(galaxy, bundles_dir):
    # First poll: collection still populating ("new"); second poll: ok with ok leaf.
    _add_wait_invocation(
        galaxy,
        "inv1",
        ["ok"],
        state="completed",
        output_collections={"per_og": {"id": "hdca1", "src": "hdca"}},
    )
    galaxy.collections["hdca1"] = [
        {"id": "hdca1", "populated_state": "new", "collection_id": "col1"},
        {"id": "hdca1", "populated_state": "ok", "collection_id": "col1"},
    ]
    galaxy.collection_contents[("hdca1", "col1")] = [
        {"element_type": "hda", "object": {"id": "leaf1", "state": "ok"}}
    ]
    pub = make_publisher(galaxy, bundles_dir)
    assert pub.wait("inv1")["id"] == "inv1"

    # Failed leaf inside populated output collection raises InvocationFailed.
    _add_wait_invocation(
        galaxy,
        "inv2",
        ["ok"],
        state="completed",
        output_collections={"per_og": {"id": "hdca2", "src": "hdca"}},
    )
    galaxy.collections["hdca2"] = {
        "id": "hdca2",
        "populated_state": "ok",
        "collection_id": "col2",
    }
    galaxy.collection_contents[("hdca2", "col2")] = [
        {"element_type": "hda", "object": {"id": "leaf_bad", "state": "error"}}
    ]
    with pytest.raises(InvocationFailed, match="leaf_bad is error"):
        pub.wait("inv2")

    # Failed collection population raises InvocationFailed.
    _add_wait_invocation(
        galaxy,
        "inv3",
        ["ok"],
        state="completed",
        output_collections={"per_og": {"id": "hdca3", "src": "hdca"}},
    )
    galaxy.collections["hdca3"] = {
        "id": "hdca3",
        "populated_state": "failed",
        "populated_state_message": "boom",
    }
    with pytest.raises(InvocationFailed, match="failed to populate: boom"):
        pub.wait("inv3")


def test_wait_checks_nested_galaxy_output_collections_and_pagination(
    galaxy, bundles_dir, monkeypatch
):
    monkeypatch.setattr(asset_publisher, "COLLECTION_PAGE", 2)
    _add_wait_invocation(
        galaxy,
        "inv_nested_ok",
        ["ok"],
        state="completed",
        output_collections={"nested": {"id": "hdca_nested", "src": "hdca"}},
    )
    # Galaxy /contents/{parent_id} returns DCObject with id + populated (bool),
    # no populated_state, no collection_id, and no inline elements.
    galaxy.collections["hdca_nested"] = {
        "id": "hdca_nested",
        "populated_state": "ok",
        "collection_id": "col_outer",
    }
    galaxy.collection_contents[("hdca_nested", "col_outer")] = [
        {
            "id": "dce_1",
            "element_type": "dataset_collection",
            "object": {
                "id": "col_inner_1",
                "collection_type": "paired",
                "populated": True,
            },
        },
        {
            "id": "dce_2",
            "element_type": "dataset_collection",
            "object": {
                "id": "col_inner_2",
                "collection_type": "paired",
                "populated": True,
            },
        },
        {
            "id": "dce_3",
            "element_type": "dataset_collection",
            "object": {
                "id": "col_inner_3",
                "collection_type": "paired",
                "populated": True,
            },
        },
    ]
    galaxy.collection_contents[("hdca_nested", "col_inner_1")] = [
        {"id": "dce_1a", "element_type": "hda", "object": {"id": "l1", "state": "ok"}},
    ]
    galaxy.collection_contents[("hdca_nested", "col_inner_2")] = [
        {"id": "dce_2a", "element_type": "hda", "object": {"id": "l2", "state": "ok"}},
    ]
    galaxy.collection_contents[("hdca_nested", "col_inner_3")] = [
        {"id": "dce_3a", "element_type": "hda", "object": {"id": "l3", "state": "ok"}},
    ]
    pub = make_publisher(galaxy, bundles_dir, invocation_timeout=0.05)
    assert pub.wait("inv_nested_ok")["id"] == "inv_nested_ok"

    # A failed leaf on page 2 of a nested subcollection fails wait().
    galaxy.collection_contents[("hdca_nested", "col_inner_3")] = [
        {"id": "dce_3a", "element_type": "hda", "object": {"id": "l3", "state": "ok"}},
        {"id": "dce_3b", "element_type": "hda", "object": {"id": "l4", "state": "ok"}},
        {
            "id": "dce_3c",
            "element_type": "hda",
            "object": {"id": "l_err", "state": "error"},
        },
    ]
    with pytest.raises(InvocationFailed, match="l_err is error"):
        pub.wait("inv_nested_ok")


def test_wait_rejects_collection_hda_without_object_id(galaxy, bundles_dir):
    _add_wait_invocation(
        galaxy,
        "inv_no_obj",
        ["ok"],
        state="completed",
        output_collections={"col": {"id": "hdca_no_obj", "src": "hdca"}},
    )
    galaxy.collections["hdca_no_obj"] = {
        "id": "hdca_no_obj",
        "populated_state": "ok",
        "collection_id": "col_no_obj",
    }
    # elem["id"] is the DCE id, not an HDA id; querying /api/datasets/dce_only 404s.
    galaxy.collection_contents[("hdca_no_obj", "col_no_obj")] = [
        {"id": "dce_only", "element_type": "hda", "object": None}
    ]
    pub = make_publisher(galaxy, bundles_dir)
    with pytest.raises(InvocationFailed, match="no dataset id"):
        pub.wait("inv_no_obj")


def test_wait_supports_inline_elements_and_missing_leaf_state(galaxy, bundles_dir):
    ds_id = galaxy.add_dataset(b"leaf", "txt", "h1")
    galaxy.datasets[ds_id]["state"] = "ok"
    _add_wait_invocation(
        galaxy,
        "inv_inline",
        ["ok"],
        state="completed",
        output_collections={"col": {"id": "hdca_inline", "src": "hdca"}},
    )
    galaxy.collections["hdca_inline"] = {
        "id": "hdca_inline",
        "populated_state": "ok",
        "elements": [{"element_type": "hda", "object": {"id": ds_id}}],
    }
    pub = make_publisher(galaxy, bundles_dir)
    assert pub.wait("inv_inline")["id"] == "inv_inline"


@pytest.mark.parametrize(
    "bad_state",
    ["skipped", "empty", "deferred", "failed_metadata", "discarded", "paused"],
)
def test_wait_fails_fast_on_terminal_non_ok_collection_leaf(
    galaxy, bundles_dir, bad_state
):
    _add_wait_invocation(
        galaxy,
        "inv_bad_leaf",
        ["ok"],
        state="completed",
        output_collections={"col": {"id": "hdca_bad", "src": "hdca"}},
    )
    galaxy.collections["hdca_bad"] = {
        "id": "hdca_bad",
        "populated_state": "ok",
        "collection_id": "col_bad",
    }
    galaxy.collection_contents[("hdca_bad", "col_bad")] = [
        {"element_type": "hda", "object": {"id": "leaf_x", "state": bad_state}}
    ]
    pub = make_publisher(galaxy, bundles_dir, invocation_timeout=0.05)
    with pytest.raises(InvocationFailed, match=f"leaf_x is {bad_state}"):
        pub.wait("inv_bad_leaf")
    assert galaxy.job_polls == 1


def test_wait_rejects_skipped_scalar_output_dataset(galaxy, bundles_dir):
    ds_id = galaxy.add_dataset(b"null", "expression.json", "h1")
    galaxy.datasets[ds_id]["state"] = "skipped"
    _add_wait_invocation(
        galaxy,
        "inv_skip_out",
        ["ok", "skipped"],
        state="completed",
        outputs={"out": {"id": ds_id, "src": "hda"}},
    )
    pub = make_publisher(galaxy, bundles_dir)
    with pytest.raises(InvocationFailed, match=f"output out \\({ds_id}\\) is skipped"):
        pub.wait("inv_skip_out")


def test_wait_polls_running_collection_leaf_until_ok(galaxy, bundles_dir):
    _add_wait_invocation(
        galaxy,
        "inv_leaf_poll",
        ["ok"],
        state="completed",
        output_collections={"col": {"id": "hdca_poll", "src": "hdca"}},
    )
    galaxy.collections["hdca_poll"] = {
        "id": "hdca_poll",
        "populated_state": "ok",
        "collection_id": "col_poll",
    }
    contents = [
        [{"element_type": "hda", "object": {"id": "leaf_run", "state": "running"}}],
        [{"element_type": "hda", "object": {"id": "leaf_run", "state": "ok"}}],
    ]
    galaxy.collection_contents[("hdca_poll", "col_poll")] = contents
    pub = make_publisher(galaxy, bundles_dir)
    assert pub.wait("inv_leaf_poll")["id"] == "inv_leaf_poll"
    assert galaxy.job_polls == 2


@pytest.mark.parametrize("bad_job_state", ["stopped", "deleting", "failed", "deleted"])
def test_wait_fails_fast_on_terminal_or_deleting_job_states(
    galaxy, bundles_dir, bad_job_state
):
    _add_wait_invocation(
        galaxy, "inv_job", ["running", bad_job_state], state="scheduled"
    )
    bad_id = galaxy.jobs["inv_job"][1]["id"]
    pub = make_publisher(galaxy, bundles_dir)
    with pytest.raises(InvocationFailed, match=f"job {bad_id} is {bad_job_state}"):
        pub.wait("inv_job")
    assert galaxy.job_polls == 1


def test_wait_fails_fast_on_paused_subworkflow_job(galaxy, bundles_dir):
    _add_wait_invocation(
        galaxy,
        "inv_sub",
        ["running"],
        state="scheduled",
        subworkflow_job_states=["paused"],
        subworkflow_state="scheduled",
    )
    sub_job_id = galaxy.jobs[next(iter(galaxy.subinvocations))][0]["id"]
    pub = make_publisher(galaxy, bundles_dir)
    with pytest.raises(InvocationFailed, match=f"job {sub_job_id} is paused"):
        pub.wait("inv_sub")
    assert galaxy.job_polls == 2


def test_publisher_rejects_operator_input_for_fixed_parameter(
    galaxy, producer, inputs, bundles_dir
):
    data = producer.model_dump()
    data["inputs"].append(
        {
            "label": "threads",
            "kind": "parameter",
            "param_type": "integer",
            "value": 4,
        }
    )
    param_producer = Producer.model_validate(data)
    pub = make_publisher(galaxy, bundles_dir)
    with pytest.raises(InputError, match="unknown threads"):
        pub.run(
            param_producer, ACCESSION, {**inputs, "threads": "https://example.org/t"}
        )
