import json
import logging
from typing import List, Optional

from fastmcp import FastMCP

from app.core.errors import CallerInputError
from app.services.asset_catalog import AssetCatalog
from app.services.catalog_data import CatalogData
from app.services.ena_service import ENAService
from app.services.galaxy_service import GalaxyService
from app.services.sra_mirror import SRAMirrorService
from app.services.tools import asset_tools, logan_mcp, logan_tools
from app.services.tools.catalog_tools import AssistantDeps

logger = logging.getLogger(__name__)

ENA_RESULT_CAP = 50


def create_mcp_server(
    catalog_data: CatalogData,
    ena_service: ENAService,
    sra_mirror: Optional[SRAMirrorService] = None,
    galaxy: Optional[GalaxyService] = None,
    asset_catalog: Optional[AssetCatalog] = None,
) -> FastMCP:
    # Opt-in: the SRA mirror tools only exist when a mirror file is configured
    # and openable. A default deploy (no SRA_MIRROR_PATH) advertises exactly
    # the tools it does today -- same discipline as the assistant prompt.
    sra_enabled = sra_mirror is not None and sra_mirror.is_available()
    logan_enabled = galaxy is not None and galaxy.is_available()
    assets_enabled = asset_catalog is not None and asset_catalog.is_available()

    # Count only what the tools will actually return (assembly-scoped, each
    # workflow once even when it's in several categories), so this matches
    # brc://catalog/summary.
    wf_count = len(catalog_data.get_all_workflows())
    instructions = (
        "BRC Analytics provides curated genomic data for infectious disease and "
        "eukaryotic pathogen research. This server exposes the full catalog "
        f"({len(catalog_data.organisms):,} organisms, "
        f"{len(catalog_data.assemblies):,} assemblies, "
        f"{wf_count} analysis workflows) and "
        "sequencing data search via the European Nucleotide Archive (ENA).\n\n"
        "Use the catalog tools to explore organisms, assemblies, and workflows. "
        "Use the ENA tools to find raw sequencing data for a given organism."
    )
    if sra_enabled:
        instructions += (
            "\n\nThis server also exposes a local SRA metadata mirror "
            "(search_sra, sra_data_summary, get_sra_study_runs): fast, "
            "structured multi-facet search (platform / assay type / country / "
            "release date) over every public SRA run as of the mirror's "
            "build, resilient to ENA/EBI outages. Prefer the SRA tools for "
            "broad or filtered 'what data exists' queries; prefer the ENA "
            "tools (search_ena, search_ena_keywords) for submissions newer "
            "than the mirror."
        )
    if logan_enabled:
        instructions += (
            "\n\nThis server also runs Logan sequence searches (kmindex over "
            "SRA, the same search as /logan-search): logan_submit starts one "
            "and returns a job_id at once; logan_job_status says when it has "
            "finished; logan_cohort gives whole-match-set counts and facets "
            "(the only honest numbers for a search) and logan_hits a page of "
            "score-ranked hits with SRA metadata. Merged results are cached "
            "for a couple of hours; when they aren't, logan_cohort and "
            "logan_hits answer 'building' with retry_after_seconds while the "
            "merge runs, so wait that long and ask again. Send a partner key "
            "as an X-API-Key header to search on that partner's budget."
        )
    if assets_enabled:
        instructions += (
            "\n\nThis server also exposes the published Galaxy asset catalog "
            "(list_assembly_assets, get_asset_bundle): curated workflow outputs "
            "(genome alignments, projected gene annotations, read coverage) "
            "published for BRC assemblies, including stable file URLs, Workflow "
            "Run RO-Crates, and structured scalar metrics in `properties`."
        )
    mcp = FastMCP("BRC Analytics", instructions=instructions)

    # Catalog tools use two error conventions:
    # - Single-entity lookups (get_organism, get_assembly_details, etc.) raise
    #   CallerInputError when the entity doesn't exist, since there's no
    #   meaningful empty response for a specific ID lookup. It's the caller's
    #   mistake, so it reaches the client as a tool error but not Sentry.
    # - Multi-result searches (search_organisms, get_assemblies, etc.) return
    #   {"count": 0, ...} with an empty list, since zero results is a valid
    #   search outcome.

    # -- Catalog tools (sync, in-memory) --

    @mcp.tool()
    def search_organisms(query: str, limit: int = 10) -> dict:
        """Search BRC organisms by name, taxonomy ID, or taxonomic group.
        Returns matching organisms with taxonomy, assembly count, and priority info."""
        results = catalog_data.search_organisms(query, limit=limit)
        return {"count": len(results), "organisms": results}

    @mcp.tool()
    def get_organism(taxonomy_id: str) -> dict:
        """Get a single organism by its NCBI taxonomy ID."""
        result = catalog_data.get_organism_by_taxonomy_id(taxonomy_id)
        if not result:
            raise CallerInputError(
                f"No organism found with taxonomy ID '{taxonomy_id}'"
            )
        return result

    @mcp.tool()
    def get_assemblies(taxonomy_id: str) -> dict:
        """List genome assemblies for an organism (by NCBI taxonomy ID).
        Returns accession, level, ploidy, coverage, and annotation status."""
        results = catalog_data.get_assemblies_for_organism(taxonomy_id)
        return {"count": len(results), "assemblies": results}

    @mcp.tool()
    def get_assembly_details(accession: str) -> dict:
        """Get full details of a genome assembly by accession
        (e.g. GCF_000005845.2)."""
        result = catalog_data.get_assembly_details(accession)
        if not result:
            raise CallerInputError(f"No assembly found with accession '{accession}'")
        return result

    @mcp.tool()
    def list_workflow_categories() -> dict:
        """List all workflow categories (e.g. Variant calling, Transcriptomics)
        with their workflow counts."""
        cats = catalog_data.get_workflow_categories()
        return {"categories": cats}

    @mcp.tool()
    def get_workflows_in_category(category: str) -> dict:
        """Get all workflows in a category. Use the category key (e.g. VARIANT_CALLING)
        or display name (e.g. 'Variant calling')."""
        results = catalog_data.get_workflows_in_category(category)
        return {"count": len(results), "workflows": results}

    @mcp.tool()
    def get_compatible_workflows(ploidies: List[str], taxonomy_id: str = "") -> dict:
        """Find workflows compatible with given ploidy values and optional taxonomy ID.
        Ploidy values are e.g. 'HAPLOID', 'DIPLOID' (case-insensitive)."""
        results = catalog_data.get_compatible_workflows(ploidies, taxonomy_id)
        return {"count": len(results), "workflows": results}

    @mcp.tool()
    def get_workflow_details(iwc_id: str) -> dict:
        """Get full details of a workflow.
        Accepts the workflow's IWC id (e.g. rnaseq-pe-main) or its TRS id
        (e.g. #workflow/github.com/iwc-workflows/rnaseq-pe/main, with or without
        a /versions/... suffix)."""
        result = catalog_data.get_workflow_details(iwc_id)
        if not result:
            raise CallerInputError(f"No workflow found with IWC ID '{iwc_id}'")
        return result

    @mcp.tool()
    def check_compatibility(iwc_id: str, accession: str) -> dict:
        """Check whether a workflow is compatible with a specific genome assembly.
        Returns compatibility status and any issues (ploidy/taxonomy mismatches).
        Accepts the workflow's IWC id (e.g. rnaseq-pe-main) or its TRS id
        (e.g. #workflow/github.com/iwc-workflows/rnaseq-pe/main, with or without
        a /versions/... suffix)."""
        return catalog_data.check_workflow_assembly_compatibility(iwc_id, accession)

    @mcp.tool()
    def resolve_workflow_inputs(iwc_id: str, accession: str) -> dict:
        """Resolve deterministic workflow inputs for a workflow + assembly pair.
        Returns resolved values (reference genome URL, gene model, accession)
        and unresolved inputs the researcher must provide (sequencing data).
        Also includes compatibility check results.
        Accepts the workflow's IWC id (e.g. rnaseq-pe-main) or its TRS id
        (e.g. #workflow/github.com/iwc-workflows/rnaseq-pe/main, with or without
        a /versions/... suffix)."""
        return catalog_data.resolve_workflow_inputs(iwc_id, accession)

    # -- ENA tools (async, HTTP) --

    @mcp.tool()
    async def search_ena(taxonomy_id: str) -> dict:
        """Search ENA for sequencing runs by taxonomy ID.
        Returns up to 50 read run records. Check has_more to see if
        additional results exist beyond the cap."""
        try:
            result = await ena_service.search_by_taxonomy(
                taxonomy_id, limit=ENA_RESULT_CAP + 1
            )
        except Exception as e:
            raise ValueError(f"ENA search failed: {e}") from e
        data = result.get("data", [])
        has_more = len(data) > ENA_RESULT_CAP
        capped = data[:ENA_RESULT_CAP]
        return {"count": len(capped), "has_more": has_more, "records": capped}

    @mcp.tool()
    async def search_ena_keywords(keywords: List[str]) -> dict:
        """Search the European Nucleotide Archive by keywords (organism names,
        library strategies like RNA-Seq/WGS, platforms like Illumina/PacBio).
        Pass one facet per keyword. Free-text keywords outside those
        categories are rejected with an error listing what is supported;
        for organisms outside the supported genera use search_ena with a
        taxonomy ID. Returns up to 50 read run records. Check has_more to see if
        additional results exist beyond the cap."""
        try:
            result = await ena_service.search_by_keywords(
                keywords, limit=ENA_RESULT_CAP + 1
            )
        except Exception as e:
            raise ValueError(f"ENA keyword search failed: {e}") from e
        data = result.get("data", [])
        has_more = len(data) > ENA_RESULT_CAP
        capped = data[:ENA_RESULT_CAP]
        return {"count": len(capped), "has_more": has_more, "records": capped}

    # -- SRA mirror tools (sync, local read-only DuckDB) --
    #
    # Thin wrappers over the shared SRAMirrorService. They return the service
    # dicts as-is: already JSON-friendly, and carrying useful structure (the
    # `_meta` provenance block, the `resolved` flag + spelling hint, n_returned,
    # filters_applied). Unlike the ENA tools, these don't raise on a bad input
    # -- the service returns a structured {"error": ...} or resolved=false that
    # is more useful to an agent than an exception. Result caps come from the
    # service's own clamps (search 200, get_study_runs 500).

    if sra_enabled:

        @mcp.tool()
        def search_sra(
            organism: str,
            assay_type: Optional[str] = None,
            platform: Optional[str] = None,
            country: Optional[str] = None,
            since: Optional[str] = None,
            limit: int = 50,
        ) -> dict:
            """Search the local SRA mirror for sequencing runs matching an
            organism plus optional facet filters. Fast, structured, covering
            every public SRA run as of the mirror's build. Prefer over
            search_ena for filtered "what data exists" queries.

            Args:
                organism: scientific name or NCBI taxonomy ID (e.g. "Plasmodium
                    falciparum" or "5833"). Old/new name variants both resolve.
                assay_type: optional, e.g. "RNA-Seq", "WGS", "ChIP-Seq".
                platform: optional, e.g. "ILLUMINA", "OXFORD_NANOPORE".
                country: optional country name (case-insensitive, common
                    synonyms like "UK"/"USA" accepted).
                since: optional release-date floor, ISO format (YYYY, YYYY-MM,
                    or YYYY-MM-DD).
                limit: max runs to return (default 50, capped at 200).
            """
            return sra_mirror.search_runs(
                organism=organism,
                assay_type=assay_type,
                platform=platform,
                country=country,
                since=since,
                limit=limit,
            )

        @mcp.tool()
        def sra_data_summary(organism: str) -> dict:
            """Snapshot of SRA data available for an organism: total run count,
            top platforms / assay types / countries, recent submission activity,
            and the largest BioProjects by run count. Use as the first call for
            "how much data is there for X?" on BRC pathogens.

            Args:
                organism: scientific name or NCBI taxonomy ID. Old/new name
                    variants both resolve.
            """
            return sra_mirror.summary_for_organism(organism)

        @mcp.tool()
        def get_sra_study_runs(accession: str, limit: int = 200) -> dict:
            """Get the runs belonging to a specific SRA study (SRP*/ERP*/DRP*)
            or BioProject (PRJNA*/PRJEB*/PRJDB*).

            Args:
                accession: SRA study or BioProject accession.
                limit: max runs to return (default 200, capped at 500).
            """
            return sra_mirror.get_study_runs(accession, limit=limit)

        logger.info("SRA mirror tools registered on MCP server")

    if logan_enabled:
        # The assistant-side tools return JSON strings; MCP returns dicts.
        # Same functions, one decode -- the tool bodies stay in one place.
        _deps = AssistantDeps(catalog=None, galaxy=galaxy)  # type: ignore[arg-type]

        @mcp.tool()
        async def logan_job_status(job_id: str) -> dict:
            """Check whether a Logan sequence search (kmindex job) has finished.

            Args:
                job_id: the Galaxy job id (16 or 32 hex characters) from a
                    Logan results URL (/logan-search?job=<id>).
            """
            return json.loads(await logan_tools.logan_job_status(_deps, job_id))

        @mcp.tool()
        async def logan_cohort(job_id: str) -> dict:
            """Whole-match-set summary of a finished Logan search: matched-run
            count, organism/BioProject/study/country counts, the ten most
            frequent organisms, and six metadata facets with 'other' and 'not
            recorded' rows. These are the only numbers to describe a search
            with; the pageable hit list is capped and not representative.

            Args:
                job_id: the Galaxy job id (16 or 32 hex characters) from a
                    Logan results URL.
            """
            out = json.loads(await logan_tools.logan_cohort(_deps, job_id))
            return await logan_mcp.with_rebuild(galaxy, job_id, out)

        @mcp.tool()
        async def logan_hits(job_id: str, offset: int = 0, limit: int = 25) -> dict:
            """A page of score-ranked hits from a finished Logan search with SRA
            run metadata where known. Never compute shares from a page; use
            logan_cohort.

            Args:
                job_id: the Galaxy job id (16 or 32 hex characters) from a
                    Logan results URL.
                offset: first hit to return (0-based).
                limit: hits per page (default 25, capped at 100).
            """
            out = json.loads(
                await logan_tools.logan_hits(_deps, job_id, offset=offset, limit=limit)
            )
            return await logan_mcp.with_rebuild(galaxy, job_id, out)

        @mcp.tool()
        async def logan_submit(
            sequence: str, indexes: List[str], threshold: float = 0.5
        ) -> dict:
            """Start a Logan sequence search (kmindex) over SRA and return its
            job_id right away; it does not wait for the search. Poll
            logan_job_status until it is complete, then read logan_cohort and
            logan_hits.

            Without an API key this runs as an anonymous search under the same
            per-IP hourly limit as the web page. Sending the same search again
            within ten minutes returns the job already started.

            Args:
                sequence: one FASTA record, up to 5,000 bases.
                indexes: Logan index names to search, e.g. ["GENOMIC_VRL"]
                    (see logan_list_indexes).
                threshold: minimum fraction of the query's k-mers a run must
                    share, 0.25 to 1.0 (default 0.5).
            """
            return await logan_mcp.logan_submit(sequence, indexes, threshold)

        @mcp.tool()
        async def logan_list_indexes() -> dict:
            """The Logan index names logan_submit can search. Each index covers
            one slice of SRA (e.g. GENOMIC_VRL for viral genomic runs,
            METAGENOMIC_ENV for environmental metagenomes); a search can name
            several, and searching every index takes longest.
            """
            return await logan_mcp.logan_list_indexes(galaxy)

        @mcp.tool()
        async def logan_queue() -> dict:
            """How backed up Logan searches are right now: searches waiting and
            running, how long the oldest has waited, and recent wait times.
            Covers BRC's own searches, not the whole cluster, so it says how
            ours are faring rather than predicting a start time.
            """
            return await logan_mcp.logan_queue(galaxy)

        logger.info("Logan search tools registered on MCP server")

    if assets_enabled:

        @mcp.tool()
        def list_assembly_assets(
            accession: str,
            producer: Optional[str] = None,
            limit: int = asset_tools.DEFAULT_ASSET_LIMIT,
        ) -> dict:
            """List published Galaxy-generated asset bundles for an assembly.
            Returns each producer's latest bundle (including two-assembly
            comparisons), stable file and RO-Crate URLs, and structured scalar
            metrics in `properties`."""
            return asset_tools.list_assembly_assets_dict(
                asset_catalog, accession, producer=producer, limit=limit
            )

        @mcp.tool()
        def get_asset_bundle(bundle_id: str) -> dict:
            """Get full details for one published Galaxy asset bundle by
            bundle_id, including recipe inputs, stable file and RO-Crate URLs,
            and structured scalar `properties`."""
            return asset_tools.get_asset_bundle_dict(asset_catalog, bundle_id)

        logger.info("Asset catalog tools registered on MCP server")

    # -- Catalog resources (read-only context documents) --

    @mcp.resource("brc://catalog/summary", mime_type="application/json")
    def get_catalog_summary() -> str:
        """High-level summary of the BRC Analytics catalog including counts and
        available categories."""
        categories = catalog_data.get_workflow_categories()
        summary = {
            "name": "BRC Analytics Catalog",
            "organisms_count": len(catalog_data.organisms),
            "assemblies_count": len(catalog_data.assemblies),
            "workflows_count": wf_count,
            "categories": [
                {
                    "name": c.get("name"),
                    "key": c.get("category"),
                    "workflow_count": c.get("workflowCount"),
                }
                for c in categories
            ],
            "sra_mirror_available": sra_enabled,
            "asset_catalog_available": assets_enabled,
            "asset_bundles_count": (
                len(asset_catalog)
                if assets_enabled and asset_catalog is not None
                else 0
            ),
        }
        return json.dumps(summary, indent=2)

    @mcp.resource("brc://catalog/categories", mime_type="application/json")
    def get_workflow_categories() -> str:
        """List all workflow categories in the BRC Analytics catalog."""
        return json.dumps(catalog_data.get_workflow_categories(), indent=2)

    @mcp.resource("brc://catalog/workflows", mime_type="application/json")
    def get_workflows() -> str:
        """List all assembly-scoped workflows in the BRC Analytics catalog."""
        return json.dumps(catalog_data.get_all_workflows(), indent=2)

    @mcp.resource("brc://catalog/organisms/{taxonomy_id}", mime_type="application/json")
    def get_organism_resource(taxonomy_id: str) -> str:
        """Get details for a specific organism by NCBI taxonomy ID."""
        org = catalog_data.get_organism_by_taxonomy_id(taxonomy_id)
        if not org:
            raise CallerInputError(
                f"No organism found with taxonomy ID '{taxonomy_id}'"
            )
        return json.dumps(org, indent=2)

    # -- Guided prompts --

    @mcp.prompt()
    def plan_pathogen_analysis(
        organism: str,
        analysis_type: str = "VARIANT_CALLING",
    ) -> str:
        """Guided workflow prompt for planning a genomic analysis on a
        pathogen organism. analysis_type is a workflow category key (see
        list_workflow_categories), e.g. VARIANT_CALLING or TRANSCRIPTOMICS."""
        return (
            f"I want to plan a {analysis_type} analysis for the organism "
            f"'{organism}' using BRC Analytics.\n\n"
            "Please follow these steps using the available MCP tools:\n"
            f"1. Search for '{organism}' using search_organisms (or get_organism) "
            "to resolve its NCBI taxonomy ID.\n"
            "2. Retrieve the genome assemblies for that taxonomy ID using "
            "get_assemblies.\n"
            f"3. List the workflows in the '{analysis_type}' category with "
            "get_workflows_in_category (use list_workflow_categories if that "
            "category isn't found), then keep only those that suit the chosen "
            "assembly, confirming each with check_compatibility. Don't pick a "
            "workflow from another category.\n"
            "4. Resolve workflow inputs with resolve_workflow_inputs to see what "
            "reference files are provided and what sequencing datasets are needed.\n"
            "5. Search for relevant sequencing runs using "
            f"{'search_sra or ' if sra_enabled else ''}search_ena.\n"
            "6. Provide a concise summary of the plan, selected assembly, "
            "workflow, and candidate runs."
        )

    logger.info("MCP server created")
    return mcp
