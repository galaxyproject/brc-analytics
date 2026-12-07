"""The producer registry, and checking a bundle against its producer.

Producers are YAML files in app/data/assets/producers/, one per producer
version, named `<id>-v<version>.yml`. Each names a gxformat2 workflow under
app/data/assets/; loading checks that the workflow is there and declares the
inputs and outputs the producer relies on. Where manifests live, and reading
and writing them, is asset_store's.
"""

from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

import yaml
from pydantic import ValidationError

from app.models.assets import (
    ASSEMBLY_FASTA_DATATYPE,
    BOUND_SOURCES,
    COMPARED_GENE_MODEL_GTF_SOURCE,
    RO_CRATE_DATATYPE,
    RO_CRATE_FILENAME,
    RO_CRATE_ROLE,
    BundleManifest,
    Producer,
    Subject,
    check_properties,
)
from app.services.asset_properties import EXTRACTORS
from app.services.catalog_data import assembly_fasta_url, assembly_hub_url

ASSETS_DIR = Path(__file__).resolve().parents[1] / "data" / "assets"
# Curated NCBI gene-model GTF filenames on UCSC GenArk hubs. Anything else
# (.augustus.gtf.gz, .xenoRefGene.gtf.gz, unknown suffixes) is refused as a
# liftover donor.
DONOR_GENE_MODEL_SUFFIXES = (".ncbiRefSeq.gtf.gz", ".ncbiGene.gtf.gz")
# Post-job action keys gxformat2 accepts on a step's `out:` mapping entries.
# Unknown keys (e.g. `filetype:` instead of `change_datatype:`) are silently
# ignored by gxformat2 on import, so we reject them when loading workflows.
GXFORMAT2_STEP_OUT_KEYS = frozenset(
    {
        "add_tags",
        "change_datatype",
        "delete_intermediate_datasets",
        "hide",
        "remove_tags",
        "rename",
        "set_columns",
    }
)


class RegistryError(ValueError):
    """A producer, its workflow or a manifest is invalid."""


class UnknownProducer(LookupError):
    """No producer is registered under that id and version."""


def _read_yaml(path: Path) -> Any:
    # UnicodeError too: it isn't a YAMLError, and the catalog only falls back
    # to empty on a RegistryError.
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeError as exc:
        raise RegistryError(f"{path}: not UTF-8: {exc}") from exc
    except yaml.YAMLError as exc:
        raise RegistryError(f"{path}: not valid YAML: {exc}") from exc


def _labels(section: Any, path: Path, name: str) -> Set[str]:
    """The labels a gxformat2 `inputs` or `outputs` section declares.

    gxformat2 allows a mapping keyed by label or a list of entries carrying
    `label` or `id`.
    """
    if section is None:
        return set()
    if isinstance(section, dict):
        labels = set()
        for key, entry in section.items():
            label = entry.get("label") if isinstance(entry, dict) else None
            labels.add(str(label or key))
        return labels
    if isinstance(section, list):
        labels = set()
        for entry in section:
            label = None
            if isinstance(entry, dict):
                label = entry.get("label") or entry.get("id")
            elif isinstance(entry, str):
                label = entry
            if not label:
                raise RegistryError(f"{path}: an entry in {name} has no label")
            labels.add(str(label))
        return labels
    raise RegistryError(f"{path}: {name} is neither a mapping nor a list")


def _check_steps(document: Dict[str, Any], path: Path) -> None:
    # Only this file's bytes are imported into Galaxy and hashed into the
    # workflow's tag, so a subworkflow in another file would be lost.
    # Also check step `out:` post-job action keys, which gxformat2 ignores on
    # typo instead of failing import.
    steps = document.get("steps") or {}
    step_iter = steps.values() if isinstance(steps, dict) else steps
    for step in step_iter:
        if not isinstance(step, dict):
            continue
        out = step.get("out")
        if isinstance(out, dict):
            for out_name, actions in out.items():
                if isinstance(actions, dict):
                    unknown = sorted(set(actions) - GXFORMAT2_STEP_OUT_KEYS)
                    if unknown:
                        raise RegistryError(
                            f"{path}: step output {out_name!r} has unknown "
                            f"gxformat2 action key(s) {', '.join(unknown)}"
                        )
        elif isinstance(out, list):
            for entry in out:
                if isinstance(entry, dict):
                    unknown = sorted(set(entry) - GXFORMAT2_STEP_OUT_KEYS - {"id"})
                    if unknown:
                        raise RegistryError(
                            f"{path}: step output {entry.get('id')!r} has unknown "
                            f"gxformat2 action key(s) {', '.join(unknown)}"
                        )
        run = step.get("run")
        if run is None:
            continue
        if not isinstance(run, dict):
            raise RegistryError(
                f"{path}: subworkflows must be written inline, not as run: {run!r}"
            )
        _check_steps(run, path)


def workflow_labels(path: Path) -> Tuple[Set[str], Set[str]]:
    """The input and output labels a gxformat2 workflow declares.

    Only top-level `inputs` and `outputs` count: in gxformat2 that's where
    workflow outputs are declared. Subworkflow steps are fine: run asks
    Galaxy for exact tool versions, which Galaxy checks through
    subworkflows, and the publisher waits on their jobs too.
    """
    document = _read_yaml(path)
    if not isinstance(document, dict) or document.get("class") != "GalaxyWorkflow":
        raise RegistryError(f"{path}: not a gxformat2 workflow")
    _check_steps(document, path)
    return (
        _labels(document.get("inputs"), path, "inputs"),
        _labels(document.get("outputs"), path, "outputs"),
    )


def load_producer(path: Path, assets_dir: Path = ASSETS_DIR) -> Producer:
    """Load and check one producer file.

    A workflow may declare more inputs and outputs than the producer uses
    (optional inputs, unpublished outputs); every one the producer names must
    be declared.
    """
    try:
        producer = Producer.model_validate(_read_yaml(path))
    except ValidationError as exc:
        raise RegistryError(f"{path}: {exc}") from exc
    expected_name = f"{producer.id}-v{producer.version}"
    if path.stem != expected_name:
        raise RegistryError(f"{path}: a producer file must be named {expected_name}")

    root = assets_dir.resolve()
    workflow = (root / producer.workflow.file).resolve()
    if not workflow.is_relative_to(root):
        raise RegistryError(f"{path}: the workflow file is outside {root}")
    if not workflow.is_file():
        raise RegistryError(f"{path}: workflow file {workflow} doesn't exist")

    inputs, outputs = workflow_labels(workflow)
    missing_inputs = sorted({i.label for i in producer.inputs} - inputs)
    if missing_inputs:
        raise RegistryError(
            f"{path}: the workflow has no input labelled {', '.join(missing_inputs)}"
        )
    missing_outputs = sorted({o.label for o in producer.outputs} - outputs)
    if missing_outputs:
        raise RegistryError(
            f"{path}: the workflow has no output labelled {', '.join(missing_outputs)}"
        )
    if producer.property_extractor is not None:
        extractor = EXTRACTORS.get(producer.property_extractor)
        if extractor is None:
            raise RegistryError(
                f"{path}: unknown property_extractor {producer.property_extractor!r}"
            )
        declared_roles = {o.role for o in producer.outputs}
        missing_roles = sorted(extractor.roles - declared_roles)
        if missing_roles:
            raise RegistryError(
                f"{path}: property_extractor {producer.property_extractor} requires "
                f"output roles {', '.join(missing_roles)}"
            )
    return producer


class ProducerRegistry:
    """Registered producers, by id and version."""

    def __init__(self, producers: Iterable[Producer]):
        self._producers: Dict[Tuple[str, int], Producer] = {}
        for producer in producers:
            key = (producer.id, producer.version)
            if key in self._producers:
                raise RegistryError(
                    f"producer {producer.id} v{producer.version} is registered twice"
                )
            self._producers[key] = producer

    @classmethod
    def load(cls, assets_dir: Path = ASSETS_DIR) -> "ProducerRegistry":
        """Load every producer in assets_dir/producers/."""
        paths = sorted((assets_dir / "producers").glob("*.yml"))
        return cls(load_producer(path, assets_dir) for path in paths)

    def get(self, producer_id: str, version: int) -> Producer:
        try:
            return self._producers[(producer_id, version)]
        except KeyError:
            raise UnknownProducer(
                f"no producer {producer_id} v{version} is registered"
            ) from None

    def producers(self) -> List[Producer]:
        return [self._producers[key] for key in sorted(self._producers)]


def is_valid_donor_gene_model_url(accession: str, url: str) -> bool:
    """Whether url is a curated NCBI UCSC GenArk GTF for accession.

    Donor annotations must live in the compared assembly's own hub genes/
    directory and match one of DONOR_GENE_MODEL_SUFFIXES (.ncbiRefSeq.gtf.gz
    or .ncbiGene.gtf.gz), rejecting ab initio AUGUSTUS and xenoRefGene tracks.
    """
    prefix = f"{assembly_hub_url(accession)}/genes/"
    if not url.startswith(prefix):
        return False
    remainder = url[len(prefix) :]
    if not remainder or "/" in remainder or "?" in remainder or "#" in remainder:
        return False
    if PurePosixPath(remainder).name != remainder:
        return False
    return remainder.endswith(DONOR_GENE_MODEL_SUFFIXES)


def _check_subject_compares(producer: Producer, subject: Subject) -> None:
    name = f"{producer.id} v{producer.version}"
    if producer.compares and subject.compared_to is None:
        raise RegistryError(
            f"{name} compares the assembly with another; name the other assembly"
        )
    if not producer.compares and subject.compared_to is not None:
        raise RegistryError(
            f"{name} doesn't compare assemblies, but the subject is compared_to "
            f"{subject.compared_to}"
        )
    if producer.for_gene and subject.gene is None:
        raise RegistryError(f"{name} works on one gene; name the gene")
    if not producer.for_gene and subject.gene is not None:
        raise RegistryError(
            f"{name} doesn't work on genes, but the subject is gene "
            f"{subject.gene.locus_tag}"
        )


def _bound_accession(source: str, subject: Subject) -> Optional[str]:
    spec = BOUND_SOURCES.get(source)
    if spec is None:
        return None
    return subject.compared_to if spec.compares else subject.assembly


def genome_inputs(producer: Producer, subject: Subject) -> Dict[str, Tuple[str, str]]:
    """The producer's inputs that are genomes, by label, each with the
    accession it's the genome of and the URL Galaxy fetches it from: the
    subject's assembly for source assembly_fasta, and its compared_to for
    compared_assembly_fasta.

    Raises RegistryError unless the subject has a compared_to exactly when
    the producer compares two assemblies.
    """
    _check_subject_compares(producer, subject)
    genomes: Dict[str, Tuple[str, str]] = {}
    for spec in producer.inputs:
        bound_spec = BOUND_SOURCES.get(spec.source)
        if bound_spec is None or bound_spec.datatype != ASSEMBLY_FASTA_DATATYPE:
            continue
        accession = _bound_accession(spec.source, subject)
        if accession is not None:
            genomes[spec.label] = (accession, assembly_fasta_url(accession))
    return genomes


def bound_inputs(
    producer: Producer,
    subject: Subject,
    gene_models: Optional[Mapping[str, str]] = None,
) -> Dict[str, Tuple[str, str]]:
    """Every catalog-bound input of a producer: genomes plus any
    compared_gene_model_gtf input resolved from gene_models.

    When gene_models is None, a producer with a compared_gene_model_gtf input
    raises RegistryError because the donor GTF URL comes from the catalog.
    """
    _check_subject_compares(producer, subject)
    bound: Dict[str, Tuple[str, str]] = {}
    for spec in producer.inputs:
        if spec.source not in BOUND_SOURCES:
            continue
        accession = _bound_accession(spec.source, subject)
        if accession is None:
            raise RegistryError(
                f"{producer.id} v{producer.version} has a {spec.source} input, "
                "so the subject must name a compared_to assembly"
            )
        if spec.source == COMPARED_GENE_MODEL_GTF_SOURCE:
            url = (gene_models or {}).get(accession)
            if not url or url == "None":
                raise RegistryError(
                    f"{accession} has no geneModelUrl in the BRC catalog to use as "
                    f"donor annotation for input {spec.label}"
                )
            if not is_valid_donor_gene_model_url(accession, url):
                raise RegistryError(
                    f"{accession}'s geneModelUrl ({url}) can't be used as a donor "
                    f"annotation for input {spec.label}: must be a curated NCBI "
                    f"UCSC GenArk GTF ({', '.join(DONOR_GENE_MODEL_SUFFIXES)}) "
                    f"under {accession}'s hub"
                )
            bound[spec.label] = (accession, url)
        else:
            bound[spec.label] = (accession, assembly_fasta_url(accession))
    return bound


def check_bundle(manifest: BundleManifest, producer: Producer) -> None:
    """Check a manifest publishes exactly what its producer declares.

    The manifest model checks the manifest is consistent with itself; this
    checks it against the producer: the same inputs, and for every output
    the same role, filename, datatype and index, and a compared assembly
    exactly when the producer compares two. A genome input must be recorded
    as fetched from the URL its accession names, and a donor GTF input from a
    non-AUGUSTUS GTF on the compared assembly's UCSC hub, so a subject edited
    to name another assembly doesn't load. Declared properties are checked
    against the producer's property specs. Its RO-Crate is published under
    the reserved role and filename every bundle's crate has.
    """
    where = f"bundle {manifest.bundle_id}"
    if (manifest.producer.id, manifest.producer.version) != (
        producer.id,
        producer.version,
    ):
        raise RegistryError(f"{where}: made by a different producer")
    try:
        _check_subject_compares(producer, manifest.subject)
    except RegistryError as exc:
        raise RegistryError(f"{where}: {exc}") from None
    expected_inputs = {i.label for i in producer.inputs}
    if set(manifest.recipe.inputs) != expected_inputs:
        raise RegistryError(
            f"{where}: its inputs are {sorted(manifest.recipe.inputs)}, "
            f"but the producer's are {sorted(expected_inputs)}"
        )
    for spec in producer.inputs:
        if spec.source not in BOUND_SOURCES:
            continue
        accession = _bound_accession(spec.source, manifest.subject)
        if accession is None:
            raise RegistryError(
                f"{where}: input {spec.label} requires subject.compared_to"
            )
        source = manifest.recipe.inputs[spec.label].source
        if spec.source == COMPARED_GENE_MODEL_GTF_SOURCE:
            if not is_valid_donor_gene_model_url(accession, source):
                raise RegistryError(
                    f"{where}: input {spec.label} is from {source}, which isn't a "
                    f"curated NCBI UCSC GenArk GTF for {accession}"
                )
        else:
            expected_source = assembly_fasta_url(accession)
            if source != expected_source:
                raise RegistryError(
                    f"{where}: input {spec.label} is from {source}, but "
                    f"{accession}'s genome is {expected_source}"
                )
    files = {f.role: f for f in manifest.files}
    expected_roles = {o.role for o in producer.outputs}
    if set(files) != expected_roles:
        raise RegistryError(
            f"{where}: its roles are {sorted(files)}, "
            f"but the producer's are {sorted(expected_roles)}"
        )
    for output in producer.outputs:
        file = files[output.role]
        if (file.filename, file.datatype) != (output.filename, output.datatype):
            raise RegistryError(
                f"{where}: {output.role} is {file.filename} ({file.datatype}), "
                f"but the producer publishes {output.filename} ({output.datatype})"
            )
        expected_index = output.index.filename if output.index else None
        index = file.index.filename if file.index else None
        if index != expected_index:
            raise RegistryError(
                f"{where}: {output.role}'s index is {index}, "
                f"but the producer's is {expected_index}"
            )
    try:
        check_properties(manifest.properties, producer)
    except ValueError as exc:
        raise RegistryError(f"{where}: {exc}") from None
    crate = manifest.ro_crate
    expected_crate = (RO_CRATE_ROLE, RO_CRATE_FILENAME, RO_CRATE_DATATYPE)
    if (crate.role, crate.filename, crate.datatype) != expected_crate:
        raise RegistryError(
            f"{where}: its RO-Crate is {crate.role} {crate.filename} "
            f"({crate.datatype}), but every bundle publishes it as "
            f"{RO_CRATE_ROLE} {RO_CRATE_FILENAME} ({RO_CRATE_DATATYPE})"
        )
    if crate.index is not None:
        raise RegistryError(f"{where}: its RO-Crate has an index")
