#!/usr/bin/env python3
"""Run producers in Galaxy, publish their bundles to the asset catalog, and
check published bundles.

    python -m scripts.publish_assets run --producer read-coverage --version 1 \\
        --assembly GCF_009858895.2 --input reads=sars2_reads.fastqsanger
    python -m scripts.publish_assets publish --producer read-coverage \\
        --version 1 --assembly GCF_009858895.2 --invocation f09437b8822035f7
    python -m scripts.publish_assets check [--deep] [--bundle ID]

`run` uploads the inputs, invokes the producer's workflow, waits for it and
publishes the bundle; `publish` publishes an invocation that already ran.
Either writes <bundles dir>/<accession>/<bundle_id>.json, and nothing at
all if any check fails. The bundles dir is app/data/assets/bundles unless
--bundles-dir names another, as for a run against a local Galaxy, whose
URLs don't belong in the shipped catalog. Both read GALAXY_URL and
GALAXY_API_KEY from the environment, and refuse an accession that isn't in
the BRC assembly catalog, read from CATALOG_PATH (default: the repo's
catalog/output). An input the producer binds to the assembly, like its
genome, isn't passed: Galaxy fetches it from the URL the accession names.
A producer that compares two assemblies also takes --compare-to, the other
assembly, whose genome is fetched the same way; any other refuses it.

`check` confirms that every published file, index and RO-Crate can still be
fetched by anyone at its recorded size (and, with --deep, sha256), and that
each manifest still matches its producer. It uses no key, and exits non-zero
if anything is wrong.
"""

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional

from pydantic import TypeAdapter, ValidationError

from app.models.assets import Accession, GalaxyId
from app.services.asset_check import check_bundles
from app.services.asset_galaxy import (
    AnonymousClient,
    GalaxyClient,
    PublishError,
    check_galaxy_url,
)
from app.services.asset_publisher import (
    AlreadyPublished,
    AssetPublisher,
    PublishResult,
)
from app.services.asset_registry import ProducerRegistry, RegistryError, UnknownProducer
from app.services.asset_store import BUNDLES_DIR
from app.services.catalog_data import CatalogData

logger = logging.getLogger("publish_assets")

EXIT_FAILED = 1
EXIT_ALREADY_PUBLISHED = 3


def _repo_catalog() -> str:
    """The repo's built catalog, for a run from a checkout. Worked out only
    when CATALOG_PATH isn't set: in the Docker image, where the backend's
    own default (/catalog/output) applies, scripts/ is too shallow for it."""
    return str(Path(__file__).resolve().parents[3] / "catalog" / "output")


def catalog_assemblies() -> FrozenSet[str]:
    """The accessions in the BRC assembly catalog, loaded as the backend
    loads it, from CATALOG_PATH, else the repo's catalog."""
    directory = os.environ.get("CATALOG_PATH") or _repo_catalog()
    accessions = frozenset(
        str(a["accession"])
        for a in CatalogData(directory).assemblies
        if a.get("accession")
    )
    # CatalogData only logs a missing file; without this every accession
    # would read as unknown.
    if not accessions:
        raise ValueError(
            f"no assemblies in {directory}/assemblies.json; set CATALOG_PATH "
            "to the built catalog"
        )
    return accessions


def _accession(value: str) -> str:
    try:
        return TypeAdapter(Accession).validate_python(value)
    except ValidationError:
        raise argparse.ArgumentTypeError(
            f"not an assembly accession: {value}"
        ) from None


def _galaxy_id(value: str) -> str:
    try:
        return TypeAdapter(GalaxyId).validate_python(value)
    except ValidationError:
        raise argparse.ArgumentTypeError(f"not a Galaxy id: {value}") from None


def parse_inputs(values: List[str]) -> Dict[str, str]:
    """LABEL=PATH_OR_URL arguments, by label."""
    inputs: Dict[str, str] = {}
    for value in values:
        label, sep, source = value.partition("=")
        if not sep or not label or not source:
            raise ValueError(f"--input {value}: expected LABEL=PATH_OR_URL")
        if label in inputs:
            raise ValueError(f"--input {label} is given twice")
        inputs[label] = source
    return inputs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    def producer_args(command: argparse.ArgumentParser) -> None:
        command.add_argument("--producer", required=True, help="producer id")
        command.add_argument(
            "--version", required=True, type=int, help="producer version"
        )
        command.add_argument(
            "--assembly", required=True, type=_accession, help="assembly accession"
        )
        command.add_argument(
            "--compare-to",
            type=_accession,
            metavar="ACCESSION",
            help="the assembly to compare with, for a producer that compares "
            "two (required for one, refused otherwise)",
        )
        command.add_argument(
            "--bundles-dir",
            type=Path,
            default=BUNDLES_DIR,
            help="where to write the manifest (default: the shipped bundles)",
        )
        command.add_argument(
            "--force",
            action="store_true",
            help="publish even if this recipe is already published, as a new "
            "bundle beside the old (a run already published is never replaced)",
        )
        command.add_argument(
            "--poll-interval", type=float, default=5.0, help="seconds between polls"
        )
        command.add_argument(
            "--timeout",
            type=float,
            default=24 * 3600.0,
            help="seconds to wait for the invocation",
        )

    run = commands.add_parser(
        "run", help="upload inputs, invoke the workflow, wait and publish"
    )
    producer_args(run)
    run.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="LABEL=PATH_OR_URL",
        help="a workflow input, by label; repeat for each",
    )
    run.add_argument(
        "--intermediate-object-store",
        help="preferred object store for intermediate datasets",
    )
    run.add_argument(
        "--outputs-object-store", help="preferred object store for workflow outputs"
    )

    publish = commands.add_parser(
        "publish", help="publish an invocation that already ran"
    )
    producer_args(publish)
    publish.add_argument("--invocation", required=True, type=_galaxy_id)

    check = commands.add_parser(
        "check",
        help="check published files are still public and unchanged (no key needed)",
    )
    check.add_argument(
        "--bundles-dir",
        type=Path,
        default=BUNDLES_DIR,
        help="where the manifests are (default: the shipped bundles)",
    )
    check.add_argument("--bundle", metavar="ID", help="check only this bundle")
    check.add_argument(
        "--deep",
        action="store_true",
        help="also download every file and compare its sha256",
    )
    check.add_argument(
        "--timeout", type=float, default=60.0, help="seconds allowed per request"
    )
    return parser


def _summary(result: PublishResult) -> str:
    manifest = result.manifest
    try:
        path = result.path.relative_to(Path.cwd())
    except ValueError:
        path = result.path
    subject = manifest.subject
    lines = [f"bundle:     {manifest.bundle_id}"]
    if subject.compared_to is not None:
        lines.append(f"compared:   {subject.assembly} vs {subject.compared_to}")
    lines += [
        f"manifest:   {path}",
        f"invocation: {manifest.galaxy.invocation_id} "
        f"(history {manifest.galaxy.history_id})",
    ]
    for file in manifest.published():
        lines.append(f"  {file.filename}: {file.size} bytes")
    return "\n".join(lines)


def check(args: argparse.Namespace) -> int:
    """The check command: one line per problem, then a summary."""
    with AnonymousClient(timeout=args.timeout) as client:
        report = check_bundles(
            client, bundles_dir=args.bundles_dir, bundle_id=args.bundle, deep=args.deep
        )
    for problem in report.problems:
        print(problem)
    print(report.summary())
    return 0 if report.ok else EXIT_FAILED


def main(argv: Optional[List[str]] = None) -> int:
    """Run the command; the process exit status."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # httpx logs every request line; the publisher logs what matters.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.command == "check":
        return check(args)

    galaxy_url = os.environ.get("GALAXY_URL")
    api_key = os.environ.get("GALAXY_API_KEY")
    if not galaxy_url or not api_key:
        print("error: set GALAXY_URL and GALAXY_API_KEY", file=sys.stderr)
        return EXIT_FAILED

    try:
        check_galaxy_url(galaxy_url)
        inputs = parse_inputs(args.input) if args.command == "run" else {}
        producer = ProducerRegistry.load().get(args.producer, args.version)
        assemblies = catalog_assemblies()
    except (ValueError, RegistryError, UnknownProducer) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILED

    with GalaxyClient(galaxy_url, api_key) as client:
        publisher = AssetPublisher(
            client,
            assemblies,
            bundles_dir=args.bundles_dir,
            poll_interval=args.poll_interval,
            invocation_timeout=args.timeout,
        )
        try:
            if args.command == "run":
                started = publisher.run(
                    producer,
                    args.assembly,
                    inputs,
                    force=args.force,
                    intermediate_object_store_id=args.intermediate_object_store,
                    outputs_object_store_id=args.outputs_object_store,
                    compared_to=args.compare_to,
                )
                invocation_id = started.invocation_id
            else:
                invocation_id = args.invocation
            result = publisher.publish(
                producer,
                args.assembly,
                invocation_id,
                force=args.force,
                compared_to=args.compare_to,
            )
        except AlreadyPublished as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_ALREADY_PUBLISHED
        except PublishError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_FAILED

    print(_summary(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
