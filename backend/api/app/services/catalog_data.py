import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set

from app.core.errors import CallerInputError

logger = logging.getLogger(__name__)

_TRS_VERSION_SUFFIX = re.compile(r"/versions/[^/]+$")


def trs_id_key(workflow_id: str) -> str:
    """Normalise a TRS id for lookup. The catalog stores versioned ids
    (`#workflow/github.com/iwc-workflows/rnaseq-pe/main/versions/v1.4`) but a
    model often passes the bare form, or drops the `#`; the catalog carries
    one version per workflow, so any version names the same entry."""
    key = _TRS_VERSION_SUFFIX.sub("", workflow_id.strip().lower().rstrip("/"))
    return key if key.startswith("#") else f"#{key}"


def assembly_hub_url(accession: str) -> str:
    """The base URL of an assembly's directory on UCSC's GenArk hub, without
    a trailing slash."""
    parts = accession.split("_", 1)
    if len(parts) != 2 or len(parts[1]) < 9:
        raise ValueError(f"Invalid accession format: '{accession}'")
    prefix, suffix = parts
    return (
        "https://hgdownload.soe.ucsc.edu/hubs/"
        f"{prefix}/"
        f"{suffix[:3]}/{suffix[3:6]}/{suffix[6:9]}/"
        f"{accession}"
    )


def assembly_fasta_url(accession: str) -> str:
    """The URL of an assembly's gzipped FASTA on UCSC's GenArk hub, as the
    site fills in ASSEMBLY_FASTA_URL. The asset publisher fetches genomes
    from it too, so both build it here.

    Released asset manifests record this URL as their genome inputs' source,
    and a manifest loads only while that still equals what this returns
    (check_bundle in asset_registry.py). Changing the form here therefore
    drops every released bundle from the catalog; if the site's URL has to
    move, give the asset catalog its own copy of the old form first."""
    return f"{assembly_hub_url(accession)}/{accession}.fa.gz"


def gene_model_url(assembly: Mapping[str, Any]) -> Optional[str]:
    """An assembly's geneModelUrl from the BRC catalog, or None when absent.

    The catalog JSON uses the literal string "None" (not null) for assemblies
    without a gene model."""
    url = assembly.get("geneModelUrl")
    if not url or url == "None":
        return None
    return str(url)


def _is_assembly_scope(wf: Dict[str, Any]) -> bool:
    """The guided single-organism/single-assembly flow can't drive ORGANISM- or
    comparative-scoped workflows, so they're hidden from the workflow-enumeration
    tools (matching the frontend's default ASSEMBLY-only view). Missing scope
    defaults to ASSEMBLY."""
    return (wf.get("scope") or "ASSEMBLY") == "ASSEMBLY"


def _clean_str(value: Any) -> Optional[str]:
    """Return a stripped non-empty string, or None for blank/non-string values."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


class CatalogData:
    """
    Loads the BRC catalog (organisms, assemblies, workflows, and optional
    pangenomes) into memory for the MCP server, assistant, and asset API.
    """

    def __init__(self, catalog_path: str):
        self.catalog_path = Path(catalog_path)
        self.organisms: List[Dict[str, Any]] = []
        self.assemblies: List[Dict[str, Any]] = []
        self.workflow_categories: List[Dict[str, Any]] = []
        self._pangenomes: List[Dict[str, Any]] = []

        # Lookup indexes built after loading
        self._organisms_by_tax_id: Dict[str, Dict[str, Any]] = {}
        self._assemblies_by_accession: Dict[str, Dict[str, Any]] = {}
        self._assemblies_by_tax_id: Dict[str, List[Dict[str, Any]]] = {}
        self._assembly_names: Dict[str, str] = {}
        self._workflows_by_iwc_id: Dict[str, Dict[str, Any]] = {}
        self._iwc_id_by_trs_key: Dict[str, str] = {}
        self._lineage_by_tax_id: Dict[str, Set[str]] = {}

        self._load()

    def _load(self) -> None:
        for name in ("organisms", "assemblies", "workflows"):
            path = self.catalog_path / f"{name}.json"
            if not path.exists():
                # Error, not warning: with a file missing every lookup becomes a
                # not-found, and those are kept out of Sentry as caller errors.
                logger.error(f"Catalog file not found: {path}")
                continue
            with open(path) as f:
                data = json.load(f)
            if name == "organisms":
                self.organisms = data
            elif name == "assemblies":
                self.assemblies = data
            elif name == "workflows":
                self.workflow_categories = data
        pangenomes_path = self.catalog_path / "pangenomes.json"
        try:
            with open(pangenomes_path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            logger.info(f"Optional pangenomes overlay not found: {pangenomes_path}")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Optional display-name overlay: never take down the API over a bad file.
            logger.error(f"Failed to load pangenomes overlay {pangenomes_path}: {exc}")
        else:
            if isinstance(data, list):
                self._pangenomes = data
            else:
                logger.error(
                    f"Ignoring pangenomes overlay {pangenomes_path}: "
                    f"expected JSON list, got {type(data).__name__}"
                )
        self._build_indexes()
        wf_count = sum(len(c.get("workflows", [])) for c in self.workflow_categories)
        logger.info(
            f"CatalogData loaded: {len(self.organisms)} organisms, "
            f"{len(self.assemblies)} assemblies, {wf_count} workflows, "
            f"{len(self._pangenomes)} pangenomes"
        )

    def _build_indexes(self) -> None:
        for org in self.organisms:
            tax_id = str(org.get("ncbiTaxonomyId", ""))
            if tax_id:
                self._organisms_by_tax_id[tax_id] = org

        for asm in self.assemblies:
            accession = asm.get("accession", "")
            if accession:
                self._assemblies_by_accession[accession] = asm
                strain_name = _clean_str(asm.get("strainName"))
                if strain_name:
                    self._assembly_names[accession] = strain_name
            tax_id = str(asm.get("ncbiTaxonomyId", ""))
            if tax_id:
                self._assemblies_by_tax_id.setdefault(tax_id, []).append(asm)
            # Also index by speciesTaxonomyId so species-level lookups work
            species_tax_id = str(asm.get("speciesTaxonomyId", ""))
            if species_tax_id and species_tax_id != tax_id:
                self._assemblies_by_tax_id.setdefault(species_tax_id, []).append(asm)
            # Build lineage index: maps each taxonomy ID to the set of IDs
            # in its lineage so ancestor lookups work (e.g. "is 2 (Bacteria)
            # an ancestor of 562 (E. coli)?"). Each tax ID gets its own set
            # copy; when multiple assemblies share a tax ID, their lineages
            # are merged into that ID's set.
            lineage = asm.get("lineageTaxonomyIds", [])
            if lineage:
                lineage_strs = [str(t) for t in lineage]
                for tid in lineage_strs:
                    existing = self._lineage_by_tax_id.get(tid)
                    if existing is None:
                        self._lineage_by_tax_id[tid] = set(lineage_strs)
                    else:
                        existing.update(lineage_strs)

        # Pangenome member names take precedence over strainName (matching
        # the site's pangenome display labels in PangenomeSection), and name
        # members the assemblies catalog doesn't carry.
        pangenome_named: Dict[str, str] = {}
        for pangenome in self._pangenomes:
            if not isinstance(pangenome, dict):
                logger.warning("Skipping non-object entry in pangenomes.json")
                continue
            members = pangenome.get("members")
            if members is None:
                continue
            if not isinstance(members, list):
                logger.warning("Skipping pangenome with non-list members field")
                continue
            for member in members:
                if not isinstance(member, dict):
                    logger.warning("Skipping non-object member in pangenomes.json")
                    continue
                accession = _clean_str(member.get("accession"))
                name = _clean_str(member.get("name"))
                if accession and name:
                    prev = pangenome_named.get(accession)
                    if prev is not None and prev != name:
                        logger.warning(
                            "Duplicate pangenome label for %s: %r overridden by %r",
                            accession,
                            prev,
                            name,
                        )
                    pangenome_named[accession] = name
                    self._assembly_names[accession] = name

        # A workflow can be listed under several categories. Index it once,
        # preferring an ASSEMBLY-scope copy (the only kind the tools serve),
        # and remember every category that lists an ASSEMBLY-scope copy --
        # the same ones get_workflows_in_category returns it under.
        for cat in self.workflow_categories:
            for wf in cat.get("workflows", []):
                iwc_id = wf.get("iwcId")
                if not iwc_id:
                    continue
                existing = self._workflows_by_iwc_id.get(iwc_id)
                if existing is None or (
                    not _is_assembly_scope(existing) and _is_assembly_scope(wf)
                ):
                    categories = existing["_categories"] if existing else []
                    existing = {**wf, "_categories": categories}
                    self._workflows_by_iwc_id[iwc_id] = existing
                name = cat.get("name", "")
                if _is_assembly_scope(wf) and name not in existing["_categories"]:
                    existing["_categories"].append(name)

        # Index TRS ids from the deduplicated entries, ASSEMBLY scope first, so
        # a TRS id never resolves to a hidden copy when a servable one exists.
        indexed = sorted(
            self._workflows_by_iwc_id.items(),
            key=lambda item: not _is_assembly_scope(item[1]),
        )
        for iwc_id, wf in indexed:
            if wf.get("trsId"):
                self._iwc_id_by_trs_key.setdefault(trs_id_key(wf["trsId"]), iwc_id)

    # -- Organism methods --

    def search_organisms(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """
        Search organisms by name, taxonomy ID, or taxonomic group.
        Returns condensed records suitable for MCP responses.

        Matches on a name the organism currently holds rank ahead of matches on
        `otherNames`, which carries prior scientific names: one organism's
        superseded name can be another's current one, so a caller reading only
        the first result would otherwise get the wrong organism.
        """
        if not query.strip():
            return []
        q = query.lower()
        current_name_matches = []
        other_name_matches = []
        for org in self.organisms:
            if any(
                q in str(org.get(field, "")).lower()
                for field in (
                    "taxonomicLevelSpecies",
                    "taxonomicLevelGenus",
                    "ncbiTaxonomyId",
                    "taxonomicGroup",
                    "taxonomicLevelStrain",
                    "taxonomicLevelIsolate",
                )
            ):
                current_name_matches.append(self._condense_organism(org))
                # A full page of current-name matches can no longer be displaced,
                # so stop scanning.
                if len(current_name_matches) >= limit:
                    return current_name_matches
            elif any(q in (name or "").lower() for name in org.get("otherNames") or []):
                if len(other_name_matches) < limit:
                    other_name_matches.append(self._condense_organism(org))
        return (current_name_matches + other_name_matches)[:limit]

    def get_organism_by_taxonomy_id(self, taxonomy_id: str) -> Optional[Dict[str, Any]]:
        org = self._organisms_by_tax_id.get(str(taxonomy_id))
        if org:
            return self._condense_organism(org)
        return None

    def _condense_organism(self, org: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ncbiTaxonomyId": org.get("ncbiTaxonomyId"),
            "species": org.get("taxonomicLevelSpecies"),
            "genus": org.get("taxonomicLevelGenus"),
            "otherNames": org.get("otherNames"),
            "assemblyCount": org.get("assemblyCount"),
            "taxonomicGroup": org.get("taxonomicGroup"),
            "strain": org.get("taxonomicLevelStrain"),
            "priority": org.get("priority"),
        }

    # -- Assembly methods --

    def get_assemblies_for_organism(self, taxonomy_id: str) -> List[Dict[str, Any]]:
        assemblies = self._assemblies_by_tax_id.get(str(taxonomy_id), [])
        return [self._condense_assembly(a) for a in assemblies]

    def get_assembly_details(self, accession: str) -> Optional[Dict[str, Any]]:
        asm = self._assemblies_by_accession.get(accession)
        if asm:
            return self._condense_assembly(asm)
        return None

    def get_assembly_display_names(self, accessions: Iterable[str]) -> Dict[str, str]:
        """Display names for the requested accessions, omitting any without one."""
        names: Dict[str, str] = {}
        for accession in accessions:
            name = self._assembly_names.get(accession)
            if name:
                names[accession] = name
        return names

    def _condense_assembly(self, asm: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "accession": asm.get("accession"),
            "species": asm.get("taxonomicLevelSpecies"),
            "strain": asm.get("strainName"),
            "isolate": asm.get("isolateName"),
            "assemblyName": asm.get("assemblyName"),
            "collectionLocation": asm.get("collectionLocation"),
            "ncbiTaxonomyId": asm.get("ncbiTaxonomyId"),
            "level": asm.get("level"),
            "ploidy": asm.get("ploidy"),
            "isRef": asm.get("isRef"),
            "coverage": asm.get("coverage"),
            "length": asm.get("length"),
            "gcPercent": asm.get("gcPercent"),
            "scaffoldCount": asm.get("scaffoldCount"),
            "chromosomes": asm.get("chromosomes"),
            "annotationStatus": asm.get("annotationStatus"),
            "geneModelUrl": asm.get("geneModelUrl"),
            "ucscBrowserUrl": asm.get("ucscBrowserUrl"),
        }

    # -- Workflow methods --

    def get_workflow_categories(self) -> List[Dict[str, Any]]:
        return [
            {
                "category": cat.get("category"),
                "name": cat.get("name"),
                "description": cat.get("description"),
                "workflowCount": sum(
                    1 for wf in cat.get("workflows", []) if _is_assembly_scope(wf)
                ),
            }
            for cat in self.workflow_categories
        ]

    def get_workflows_in_category(self, category: str) -> List[Dict[str, Any]]:
        cat_lower = category.lower()
        for cat in self.workflow_categories:
            if (
                cat.get("category", "").lower() == cat_lower
                or cat.get("name", "").lower() == cat_lower
            ):
                return [
                    self._condense_workflow(wf, cat.get("name", ""))
                    for wf in cat.get("workflows", [])
                    if _is_assembly_scope(wf)
                ]
        return []

    def get_compatible_workflows(
        self, ploidies: List[str], taxonomy_id: str = ""
    ) -> List[Dict[str, Any]]:
        """Find workflows compatible with given ploidies and optional taxonomy ID."""
        # The catalog stores ploidy upper-case; accept 'haploid' too.
        ploidies = [p.upper() for p in ploidies]
        results = []
        for wf in self._assembly_workflows():
            wf_ploidy = wf.get("ploidy")
            wf_tax = wf.get("taxonomyId")
            # Ploidy must match (None/ANY = universal)
            if (
                wf_ploidy is not None
                and wf_ploidy != "ANY"
                and wf_ploidy not in ploidies
            ):
                continue
            # Taxonomy must match if specified on both sides;
            # check against the full lineage so a workflow targeting
            # e.g. Bacteria (2) matches E. coli (562)
            if taxonomy_id and wf_tax is not None:
                lineage = self._lineage_by_tax_id.get(str(taxonomy_id), set())
                if str(wf_tax) not in lineage:
                    continue
            results.append(self._condense_workflow(wf))
        return results

    def get_all_workflows(self) -> List[Dict[str, Any]]:
        """Every ASSEMBLY-scope workflow once, with all its categories."""
        return [self._condense_workflow(wf) for wf in self._assembly_workflows()]

    def _assembly_workflows(self) -> List[Dict[str, Any]]:
        """Each ASSEMBLY-scope workflow once, in catalog order."""
        return [
            wf for wf in self._workflows_by_iwc_id.values() if _is_assembly_scope(wf)
        ]

    def _find_workflow(self, workflow_id: str) -> Optional[Dict[str, Any]]:
        """Look up a workflow by IWC id or TRS id. Returns it regardless of
        scope -- callers apply the ASSEMBLY-scope check."""
        wf = self._workflows_by_iwc_id.get(workflow_id)
        if wf is None and workflow_id:
            iwc_id = self._iwc_id_by_trs_key.get(trs_id_key(workflow_id))
            wf = self._workflows_by_iwc_id.get(iwc_id) if iwc_id else None
        return wf

    def get_workflow_details(self, iwc_id: str) -> Optional[Dict[str, Any]]:
        wf = self._find_workflow(iwc_id)
        if wf and _is_assembly_scope(wf):
            return self._condense_workflow(wf)
        return None

    def check_workflow_assembly_compatibility(
        self, iwc_id: str, accession: str
    ) -> Dict[str, Any]:
        wf = self._find_workflow(iwc_id)
        asm = self._assemblies_by_accession.get(accession)
        if not wf or not _is_assembly_scope(wf):
            return {"compatible": False, "reason": f"Workflow '{iwc_id}' not found"}
        if not asm:
            return {"compatible": False, "reason": f"Assembly '{accession}' not found"}

        issues = []
        wf_ploidy = wf.get("ploidy")
        asm_ploidies = asm.get("ploidy", [])
        if isinstance(asm_ploidies, str):
            asm_ploidies = [asm_ploidies]
        if (
            wf_ploidy is not None
            and wf_ploidy != "ANY"
            and wf_ploidy not in asm_ploidies
        ):
            issues.append(
                f"Ploidy mismatch: workflow requires "
                f"'{wf_ploidy}', assembly is {asm_ploidies}"
            )

        wf_tax = wf.get("taxonomyId")
        asm_lineage = asm.get("lineageTaxonomyIds", [])
        if wf_tax is not None and str(wf_tax) not in [str(t) for t in asm_lineage]:
            issues.append(
                f"Taxonomy mismatch: workflow targets taxonomy {wf_tax}, "
                f"assembly taxonomy is {asm.get('ncbiTaxonomyId')}"
            )

        if issues:
            return {"compatible": False, "reason": "; ".join(issues)}
        return {
            "compatible": True,
            "workflow": wf.get("workflowName"),
            "assembly": accession,
        }

    # -- Input resolution --

    def resolve_workflow_inputs(self, iwc_id: str, accession: str) -> Dict[str, Any]:
        """Resolve deterministic workflow inputs from catalog data.

        For each workflow parameter, resolves values that can be
        computed from the assembly record (reference genome URL,
        gene model URL, accession) and flags user-supplied inputs
        (sequencing data) as unresolved.
        """
        wf = self._find_workflow(iwc_id)
        # Fail closed for non-ASSEMBLY-scope workflows: resolving inputs for one
        # would expose its name/TRS id/parameters by IWC or TRS id even though
        # the listing tools hide it (#1321).
        if not wf or not _is_assembly_scope(wf):
            raise CallerInputError(f"Workflow '{iwc_id}' not found")
        asm = self._assemblies_by_accession.get(accession)
        if not asm:
            raise CallerInputError(f"Assembly '{accession}' not found")

        resolved: Dict[str, Any] = {}
        unresolved: List[Dict[str, Any]] = []

        for param in wf.get("parameters", []):
            key = param.get("key", "")
            variable = param.get("variable")
            url_spec = param.get("url_spec")

            if url_spec:
                resolved[key] = url_spec.get("url")
            elif variable == "ASSEMBLY_ID":
                resolved[key] = accession
            elif variable == "ASSEMBLY_FASTA_URL":
                # URL is constructed from UCSC's directory convention --
                # not all assemblies may be hosted there
                resolved[key] = assembly_fasta_url(accession)
            elif variable == "GENE_MODEL_URL":
                gene_url = gene_model_url(asm)
                if gene_url:
                    resolved[key] = gene_url
                else:
                    unresolved.append(
                        {
                            "key": key,
                            "variable": variable,
                            "reason": "No gene model available for this assembly",
                        }
                    )
            elif variable in (
                "SANGER_READ_RUN_PAIRED",
                "SANGER_READ_RUN_SINGLE",
            ):
                entry: Dict[str, Any] = {
                    "key": key,
                    "variable": variable,
                }
                data_req = param.get("data_requirements")
                if data_req:
                    entry["data_requirements"] = data_req
                unresolved.append(entry)
            else:
                unresolved.append(
                    {
                        "key": key,
                        "variable": variable,
                        "reason": "Unknown parameter type",
                    }
                )

        compat = self.check_workflow_assembly_compatibility(iwc_id, accession)

        return {
            "workflow_name": wf.get("workflowName"),
            "trs_id": wf.get("trsId"),
            "resolved": resolved,
            "unresolved": unresolved,
            "compatible": compat.get("compatible", False),
            "compatibility_issues": (
                [compat["reason"]]
                if not compat.get("compatible") and "reason" in compat
                else []
            ),
        }

    def _condense_workflow(
        self, wf: Dict[str, Any], category_name: Optional[str] = None
    ) -> Dict[str, Any]:
        indexed = self._workflows_by_iwc_id.get(wf.get("iwcId") or "", {})
        categories = indexed.get("_categories", [])
        return {
            "iwcId": wf.get("iwcId"),
            "name": wf.get("workflowName"),
            "description": wf.get("workflowDescription"),
            # The category it was looked up under, else the first that lists it.
            "category": category_name or (categories[0] if categories else ""),
            "categories": list(categories),
            "ploidy": wf.get("ploidy"),
            "taxonomyId": wf.get("taxonomyId"),
            "trsId": wf.get("trsId"),
            "parameters": wf.get("parameters"),
        }
