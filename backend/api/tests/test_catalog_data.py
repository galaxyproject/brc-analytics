"""Tests for CatalogData search and lookup methods."""

import copy
import json
from pathlib import Path

import pytest

from app.services.catalog_data import AssemblyTaxa
from app.services.catalog_data import CatalogData as McpCatalogData
from app.services.tools.catalog_data import CatalogData

SAMPLE_ORGANISMS = [
    {
        "ncbiTaxonomyId": 5833,
        "taxonomicLevelSpecies": "Plasmodium falciparum",
        "taxonomicLevelGenus": "Plasmodium",
        "taxonomicLevelFamily": "Plasmodiidae",
        "otherNames": ["malaria parasite"],
        "assemblyCount": 2,
        "taxonomicGroup": ["Apicomplexa"],
        "genomes": [
            {
                "accession": "GCF_000002765.6",
                "taxonomicLevelSpecies": "Plasmodium falciparum",
                "isRef": "Yes",
                "level": "Chromosome",
                "ploidy": ["HAPLOID"],
                "length": 23332831,
                "scaffoldCount": 16,
                "scaffoldN50": 1687656,
                "gcPercent": 19.4,
                "geneModelUrl": "https://example.com/pf.gtf",
                "ucscBrowserUrl": "https://genome.ucsc.edu/cgi-bin/hgTracks?db=pf",
                "ncbiTaxonomyId": 5833,
                "speciesTaxonomyId": 5833,
            },
            {
                "accession": "GCA_000002765.3",
                "taxonomicLevelSpecies": "Plasmodium falciparum",
                "isRef": "No",
                "level": "Scaffold",
                "ploidy": ["HAPLOID"],
                "length": 22000000,
                "scaffoldCount": 100,
                "scaffoldN50": 500000,
                "gcPercent": 19.5,
                "ncbiTaxonomyId": 5833,
                "speciesTaxonomyId": 5833,
            },
        ],
    },
    {
        "ncbiTaxonomyId": 559292,
        "taxonomicLevelSpecies": "Saccharomyces cerevisiae",
        "taxonomicLevelGenus": "Saccharomyces",
        "taxonomicLevelFamily": "Saccharomycetaceae",
        "otherNames": ["yeast", "brewer's yeast", "Candida robusta"],
        "assemblyCount": 1,
        "taxonomicGroup": ["Fungi"],
        "genomes": [
            {
                "accession": "GCF_000146045.2",
                "taxonomicLevelSpecies": "Saccharomyces cerevisiae",
                "isRef": "Yes",
                "level": "Chromosome",
                "ploidy": ["HAPLOID"],
                "length": 12157105,
                "scaffoldCount": 17,
                "scaffoldN50": 924431,
                "gcPercent": 38.2,
                "geneModelUrl": "https://example.com/sc.gtf",
                "ncbiTaxonomyId": 559292,
                "speciesTaxonomyId": 559292,
            },
        ],
    },
]

SAMPLE_WORKFLOWS = [
    {
        "category": "TRANSCRIPTOMICS",
        "name": "Transcriptomics",
        "description": "RNA-Seq analysis workflows",
        "workflows": [
            {
                "iwcId": "rnaseq-pe",
                "workflowName": "RNA-Seq Paired End",
                "workflowDescription": "PE RNA-Seq analysis",
                "scope": "ASSEMBLY",
                "ploidy": "ANY",
                "trsId": "#workflow/github.com/iwc/rnaseq-pe/main",
                "parameters": [
                    {"variable": "GENE_MODEL_URL", "key": "gene_model"},
                ],
            },
        ],
    },
    {
        "category": "VARIANT_CALLING",
        "name": "Variant Calling",
        "description": "SNP/variant detection",
        "workflows": [
            {
                "iwcId": "varcall-haploid",
                "workflowName": "Variant Calling (Haploid)",
                "workflowDescription": "Haploid variant calling",
                "scope": "ASSEMBLY",
                "ploidy": "HAPLOID",
                "trsId": "#workflow/github.com/iwc/varcall-haploid/main",
                "taxonomyId": None,
                "parameters": [],
            },
            {
                "iwcId": "varcall-diploid",
                "workflowName": "Variant Calling (Diploid)",
                "workflowDescription": "Diploid variant calling",
                "scope": "ASSEMBLY",
                "ploidy": "DIPLOID",
                "trsId": "#workflow/github.com/iwc/varcall-diploid/main",
                "taxonomyId": None,
                "parameters": [],
            },
            {
                # ORGANISM-scope (assembly-building) workflow: ANY ploidy and no
                # taxonomy restriction, so it WOULD match if scope were ignored.
                # The assistant can't drive its 0/2+-assembly flow, so it must be
                # hidden from every catalog tool (#1321).
                "iwcId": "assembly-with-flye",
                "workflowName": "Assembly with Flye",
                "workflowDescription": "Long-read de novo genome assembly",
                "scope": "ORGANISM",
                "ploidy": "ANY",
                "trsId": "#workflow/github.com/iwc/assembly-with-flye/main",
                "taxonomyId": None,
                "parameters": [],
            },
        ],
    },
]


# An assembly NCBI names by isolate only, as the catalog writes it.
ISOLATE_ONLY_ASSEMBLY = {
    "accession": "GCA_014843675.1",
    "assemblyName": "ASM1484367v1",
    "collectionLocation": "China:NaBang",
    "isolateName": "NB45",
    "ncbiTaxonomyId": 5855,
    "speciesTaxonomyId": 5855,
    "strainName": None,
    "taxonomicLevelIsolate": None,
    "taxonomicLevelSpecies": "Plasmodium vivax",
    "taxonomicLevelStrain": None,
}


@pytest.fixture()
def catalog(tmp_path):
    """Write sample JSON files and return a CatalogData instance."""
    (tmp_path / "organisms.json").write_text(json.dumps(SAMPLE_ORGANISMS))
    (tmp_path / "workflows.json").write_text(json.dumps(SAMPLE_WORKFLOWS))
    return CatalogData(str(tmp_path))


# ---------- Organism search ----------


class TestSearchOrganisms:
    def test_search_by_species(self, catalog):
        results = catalog.search_organisms("plasmodium")
        assert len(results) == 1
        assert results[0]["species"] == "Plasmodium falciparum"

    def test_search_by_other_name(self, catalog):
        results = catalog.search_organisms("yeast")
        assert len(results) == 1
        assert results[0]["taxonomy_id"] == "559292"

    def test_search_by_secondary_other_name(self, catalog):
        # Matches on a non-primary name from the full list.
        results = catalog.search_organisms("brewer")
        assert len(results) == 1
        assert results[0]["taxonomy_id"] == "559292"

    def test_search_by_prior_scientific_name(self, catalog):
        # otherNames carries NCBI synonyms and equivalent names, so an organism
        # resolves under a superseded scientific name too.
        results = catalog.search_organisms("Candida robusta")
        assert len(results) == 1
        assert results[0]["species"] == "Saccharomyces cerevisiae"

    def test_current_name_ranks_above_other_name(self, tmp_path):
        # A name one organism has moved on from can still be another's current
        # name; the assistant reads the first result, so that one must lead.
        organisms = [
            {
                "ncbiTaxonomyId": 1,
                "taxonomicLevelSpecies": "Genusnovus specimen",
                "otherNames": ["Genusvetus specimen"],
                "genomes": [],
            },
            {
                "ncbiTaxonomyId": 2,
                "taxonomicLevelSpecies": "Genusvetus specimen",
                "otherNames": [],
                "genomes": [],
            },
        ]
        (tmp_path / "organisms.json").write_text(json.dumps(organisms))
        (tmp_path / "workflows.json").write_text(json.dumps([]))
        results = CatalogData(str(tmp_path)).search_organisms("Genusvetus specimen")
        assert [r["taxonomy_id"] for r in results] == ["2", "1"]

    def test_search_by_taxonomy_id(self, catalog):
        results = catalog.search_organisms("5833")
        assert len(results) == 1
        assert results[0]["species"] == "Plasmodium falciparum"

    def test_search_by_genus(self, catalog):
        results = catalog.search_organisms("saccharomyces")
        assert len(results) == 1

    def test_search_no_results(self, catalog):
        results = catalog.search_organisms("nonexistent_organism_xyz")
        assert results == []

    def test_search_limit(self, catalog):
        results = catalog.search_organisms("a", limit=1)
        assert len(results) <= 1

    def test_search_case_insensitive(self, catalog):
        results = catalog.search_organisms("PLASMODIUM")
        assert len(results) == 1

    def test_organism_summary_fields(self, catalog):
        results = catalog.search_organisms("5833")
        org = results[0]
        assert org["assembly_count"] == 2
        assert org["reference_assembly_count"] == 1
        assert org["has_gene_annotation"] is True
        assert "HAPLOID" in org["ploidies"]


# ---------- find_organism_exact (catalog grounding, #1297) ----------


class TestFindOrganismExact:
    def test_exact_species_match(self, catalog):
        org = catalog.find_organism_exact("Plasmodium falciparum")
        assert org is not None
        assert org["species"] == "Plasmodium falciparum"

    def test_case_insensitive(self, catalog):
        assert catalog.find_organism_exact("plasmodium falciparum") is not None

    def test_other_name_match(self, catalog):
        assert catalog.find_organism_exact("malaria parasite") is not None

    def test_scientific_name_beats_earlier_other_name_match(self, tmp_path):
        # otherNames carries prior scientific names, so a name one organism has
        # moved on from can still be another organism's current name -- the
        # mechanism behind Candidozyma auris keeping "Candida auris". The
        # organism that currently holds the name must win even when the
        # other-name match comes first in the catalog.
        organisms = [
            {
                "ncbiTaxonomyId": 1,
                "taxonomicLevelSpecies": "Genusnovus specimen",
                "otherNames": ["Genusvetus specimen"],
                "genomes": [],
            },
            {
                "ncbiTaxonomyId": 2,
                "taxonomicLevelSpecies": "Genusvetus specimen",
                "otherNames": [],
                "genomes": [],
            },
        ]
        (tmp_path / "organisms.json").write_text(json.dumps(organisms))
        (tmp_path / "workflows.json").write_text(json.dumps([]))
        org = CatalogData(str(tmp_path)).find_organism_exact("Genusvetus specimen")
        assert org is not None
        assert org["taxonomy_id"] == "2"

    def test_taxonomy_id_match(self, catalog):
        assert catalog.find_organism_exact("5833") is not None

    def test_non_string_taxid_input(self, catalog):
        # Robust to a non-string caller (e.g. a numeric taxid from a chip tag).
        assert catalog.find_organism_exact(5833) is not None
        assert catalog.find_organism_exact(None) is None

    def test_genus_alone_does_not_match(self, catalog):
        # search_organisms matches genus; find_organism_exact must NOT -- this is
        # the false-positive that let ungrounded species through (#1297).
        assert catalog.search_organisms("Plasmodium")  # fuzzy still matches
        assert catalog.find_organism_exact("Plasmodium") is None

    def test_partial_string_does_not_match(self, catalog):
        assert catalog.find_organism_exact("Plasmod") is None
        assert catalog.find_organism_exact("falciparum") is None

    def test_absent_organism_returns_none(self, catalog):
        assert catalog.find_organism_exact("Candida glabrata") is None

    def test_blank_returns_none(self, catalog):
        assert catalog.find_organism_exact("") is None
        assert catalog.find_organism_exact("   ") is None


# ---------- Assembly queries ----------


class TestAssemblyQueries:
    def test_get_assemblies_for_organism(self, catalog):
        assemblies = catalog.get_assemblies_for_organism("5833")
        assert len(assemblies) == 2
        accessions = {a["accession"] for a in assemblies}
        assert "GCF_000002765.6" in accessions

    def test_get_assemblies_not_found(self, catalog):
        assert catalog.get_assemblies_for_organism("99999") == []

    def test_get_assembly_details(self, catalog):
        details = catalog.get_assembly_details("GCF_000146045.2")
        assert details is not None
        assert details["is_reference"] is True
        assert details["has_gene_annotation"] is True
        assert details["taxonomy_id"] == "559292"

    def test_get_assembly_details_not_found(self, catalog):
        assert catalog.get_assembly_details("GCF_BOGUS") is None

    @pytest.mark.parametrize(
        "catalog_class", [CatalogData, McpCatalogData], ids=["assistant", "mcp"]
    )
    def test_isolate_only_assembly_has_no_none_strain(self, tmp_path, catalog_class):
        organism = {
            "ncbiTaxonomyId": 5855,
            "taxonomicLevelSpecies": "Plasmodium vivax",
            "genomes": [ISOLATE_ONLY_ASSEMBLY],
        }
        (tmp_path / "organisms.json").write_text(json.dumps([organism]))
        (tmp_path / "assemblies.json").write_text(json.dumps([ISOLATE_ONLY_ASSEMBLY]))
        (tmp_path / "workflows.json").write_text(json.dumps([]))
        details = catalog_class(str(tmp_path)).get_assembly_details("GCA_014843675.1")
        # The MCP catalog condenses to camelCase, the assistant's to snake_case.
        assert details["strain"] is None
        assert details["isolate"] == "NB45"
        assert (
            details.get("assembly_name") or details["assemblyName"]
        ) == "ASM1484367v1"
        location = details.get("collection_location") or details["collectionLocation"]
        assert location == "China:NaBang"

    def test_assembly_detail_fields(self, catalog):
        details = catalog.get_assembly_details("GCF_000002765.6")
        assert details["level"] == "Chromosome"
        assert "HAPLOID" in details["ploidy"]
        assert details["gc_percent"] == 19.4


# ---------- Workflow queries ----------


class TestWorkflowQueries:
    def test_get_workflow_categories(self, catalog):
        cats = catalog.get_workflow_categories()
        assert len(cats) == 2
        names = {c["category"] for c in cats}
        assert "TRANSCRIPTOMICS" in names
        assert "VARIANT_CALLING" in names

    def test_category_counts(self, catalog):
        cats = catalog.get_workflow_categories()
        by_cat = {c["category"]: c for c in cats}
        assert by_cat["TRANSCRIPTOMICS"]["workflow_count"] == 1
        assert by_cat["VARIANT_CALLING"]["workflow_count"] == 2

    def test_get_workflows_in_category(self, catalog):
        wfs = catalog.get_workflows_in_category("VARIANT_CALLING")
        assert len(wfs) == 2

    def test_get_workflows_case_insensitive(self, catalog):
        wfs = catalog.get_workflows_in_category("variant_calling")
        assert len(wfs) == 2

    def test_get_workflows_not_found(self, catalog):
        assert catalog.get_workflows_in_category("NONEXISTENT") == []

    def test_get_workflow_details(self, catalog):
        details = catalog.get_workflow_details("rnaseq-pe")
        assert details is not None
        assert details["name"] == "RNA-Seq Paired End"
        assert details["needs_gene_annotation"] is True

    def test_get_workflow_details_not_found(self, catalog):
        assert catalog.get_workflow_details("bogus-id") is None

    def test_visible_workflows(self, catalog):
        # Catalog order, ORGANISM scope left out.
        assert [wf["iwcId"] for wf in catalog.visible_workflows()] == [
            "rnaseq-pe",
            "varcall-haploid",
            "varcall-diploid",
        ]

    @pytest.mark.parametrize(
        "workflow_id",
        [
            "rnaseq-pe",
            "#workflow/github.com/iwc/rnaseq-pe/main",
            "workflow/github.com/iwc/rnaseq-pe/main/versions/v9",
        ],
    )
    def test_find_workflow(self, catalog, workflow_id):
        wf = catalog.find_workflow(workflow_id)
        assert wf is not None
        assert wf["iwcId"] == "rnaseq-pe"

    @pytest.mark.parametrize(
        "workflow_id",
        [
            None,
            "",
            "rnaseq",
            "rnaseq-pe-v2",
            "assembly-with-flye",
            "#workflow/github.com/iwc/assembly-with-flye/main",
        ],
    )
    def test_find_workflow_not_visible(self, catalog, workflow_id):
        assert catalog.find_workflow(workflow_id) is None

    def test_compatible_workflows_haploid(self, catalog):
        wfs = catalog.get_compatible_workflows(["HAPLOID"])
        iwc_ids = {w["iwc_id"] for w in wfs}
        assert "rnaseq-pe" in iwc_ids  # ANY ploidy
        assert "varcall-haploid" in iwc_ids
        assert "varcall-diploid" not in iwc_ids

    def test_compatible_workflows_diploid(self, catalog):
        wfs = catalog.get_compatible_workflows(["DIPLOID"])
        iwc_ids = {w["iwc_id"] for w in wfs}
        assert "rnaseq-pe" in iwc_ids
        assert "varcall-diploid" in iwc_ids
        assert "varcall-haploid" not in iwc_ids

    def test_compatible_workflows_both_ploidies(self, catalog):
        wfs = catalog.get_compatible_workflows(["HAPLOID", "DIPLOID"])
        iwc_ids = {w["iwc_id"] for w in wfs}
        assert "varcall-haploid" in iwc_ids
        assert "varcall-diploid" in iwc_ids


# ---------- Compatibility check ----------


class TestCompatibilityCheck:
    def test_compatible(self, catalog):
        result = catalog.check_workflow_assembly_compatibility(
            "varcall-haploid", "GCF_000002765.6"
        )
        assert result["compatible"] is True
        assert result["issues"] == []
        assert result["iwc_id"] == "varcall-haploid"

    def test_ploidy_mismatch(self, catalog):
        result = catalog.check_workflow_assembly_compatibility(
            "varcall-diploid", "GCF_000002765.6"
        )
        assert result["compatible"] is False
        assert any("DIPLOID" in issue for issue in result["issues"])

    def test_annotation_missing(self, catalog):
        result = catalog.check_workflow_assembly_compatibility(
            "rnaseq-pe", "GCA_000002765.3"
        )
        assert result["compatible"] is False
        assert any("annotation" in issue.lower() for issue in result["issues"])

    def test_not_found(self, catalog):
        result = catalog.check_workflow_assembly_compatibility(
            "bogus", "GCF_000002765.6"
        )
        assert result["compatible"] is False
        assert "not found" in result["reason"].lower()


# ---------- Scope filtering (#1321) ----------


class TestScopeFiltering:
    """Non-ASSEMBLY-scope workflows are hidden from every assistant tool.

    The assistant only drives the single-organism/single-assembly flow, so
    ORGANISM- and comparative-scope workflows it can't drive must not surface
    (matching the frontend's default ASSEMBLY-only view).
    """

    def test_organism_scope_absent_from_category_listing(self, catalog):
        wfs = catalog.get_workflows_in_category("VARIANT_CALLING")
        iwc_ids = {w["iwc_id"] for w in wfs}
        assert "assembly-with-flye" not in iwc_ids
        # only the two ASSEMBLY-scope workflows remain
        assert len(wfs) == 2

    def test_organism_scope_absent_from_compatible(self, catalog):
        # ANY ploidy + no taxonomy restriction would match if scope were ignored.
        wfs = catalog.get_compatible_workflows(["HAPLOID"])
        iwc_ids = {w["iwc_id"] for w in wfs}
        assert "assembly-with-flye" not in iwc_ids

    def test_organism_scope_details_returns_none(self, catalog):
        assert catalog.get_workflow_details("assembly-with-flye") is None

    def test_organism_scope_not_counted_in_categories(self, catalog):
        by_cat = {c["category"]: c for c in catalog.get_workflow_categories()}
        # VARIANT_CALLING holds 3 raw workflows but one is ORGANISM-scope.
        assert by_cat["VARIANT_CALLING"]["workflow_count"] == 2

    def test_missing_scope_defaults_to_assembly(self, tmp_path):
        # A workflow with no scope field is treated as ASSEMBLY (frontend default).
        workflows = [
            {
                "category": "OTHER",
                "name": "Other",
                "description": "No-scope workflow",
                "workflows": [
                    {
                        "iwcId": "no-scope-wf",
                        "workflowName": "Scopeless",
                        "workflowDescription": "Has no scope field",
                        "ploidy": "ANY",
                        "trsId": "#workflow/github.com/iwc/no-scope/main",
                        "parameters": [],
                    },
                ],
            },
        ]
        (tmp_path / "organisms.json").write_text(json.dumps([]))
        (tmp_path / "workflows.json").write_text(json.dumps(workflows))
        c = CatalogData(str(tmp_path))
        assert c.get_workflow_details("no-scope-wf") is not None
        assert c.get_workflow_categories()[0]["workflow_count"] == 1


# ---------- Lineage-based taxonomy matching (#1319) ----------

LINEAGE_ORGANISMS = [
    {
        "ncbiTaxonomyId": 562,
        "taxonomicLevelSpecies": "Escherichia coli",
        "taxonomicLevelGenus": "Escherichia",
        "otherNames": ["E. coli"],
        "assemblyCount": 1,
        "taxonomicGroup": ["Bacteria"],
        "genomes": [
            {
                "accession": "GCF_000005845.2",
                "taxonomicLevelSpecies": "Escherichia coli",
                "isRef": "Yes",
                "level": "Complete Genome",
                "ploidy": ["HAPLOID"],
                "geneModelUrl": "https://example.com/ecoli.gtf",
                "ncbiTaxonomyId": 562,
                "speciesTaxonomyId": 562,
                # Bacteria (2) is an ancestor of E. coli (562)
                "lineageTaxonomyIds": ["1", "131567", "2", "1224", "561", "562"],
            },
        ],
    },
    {
        "ncbiTaxonomyId": 559292,
        "taxonomicLevelSpecies": "Saccharomyces cerevisiae",
        "taxonomicLevelGenus": "Saccharomyces",
        "otherNames": ["yeast"],
        "assemblyCount": 1,
        "taxonomicGroup": ["Fungi"],
        "genomes": [
            {
                "accession": "GCF_000146045.2",
                "taxonomicLevelSpecies": "Saccharomyces cerevisiae",
                "isRef": "Yes",
                "level": "Chromosome",
                "ploidy": ["HAPLOID"],
                "ncbiTaxonomyId": 559292,
                "speciesTaxonomyId": 559292,
                # Fungal lineage -- Bacteria (2) is NOT present
                "lineageTaxonomyIds": ["1", "131567", "2759", "4751", "4932", "559292"],
            },
        ],
    },
]

LINEAGE_WORKFLOWS = [
    {
        "category": "ANNOTATION",
        "name": "Annotation",
        "description": "Annotation workflows",
        "workflows": [
            {
                "iwcId": "amr-gene-detection",
                "workflowName": "AMR Gene Detection",
                "workflowDescription": "Bacterial AMR gene detection",
                "ploidy": "HAPLOID",
                "taxonomyId": 2,  # Bacteria -- applies to all descendant taxa
                "trsId": "#workflow/github.com/iwc/amr/main",
                "parameters": [],
            },
            {
                "iwcId": "generic-assembly",
                "workflowName": "Generic Assembly",
                "workflowDescription": "Taxon-agnostic assembly",
                "ploidy": "ANY",
                "taxonomyId": None,
                "trsId": "#workflow/github.com/iwc/assembly/main",
                "parameters": [],
            },
        ],
    },
]


@pytest.fixture()
def lineage_catalog(tmp_path):
    (tmp_path / "organisms.json").write_text(json.dumps(LINEAGE_ORGANISMS))
    (tmp_path / "workflows.json").write_text(json.dumps(LINEAGE_WORKFLOWS))
    return CatalogData(str(tmp_path))


class TestLineageTaxonomyMatching:
    def test_compatible_includes_ancestor_targeted_workflow(self, lineage_catalog):
        # E. coli (562); AMR workflow targets Bacteria (2), which is in its
        # lineage, so it should be returned even though 2 != 562.
        wfs = lineage_catalog.get_compatible_workflows(["HAPLOID"], taxonomy_id="562")
        iwc_ids = {w["iwc_id"] for w in wfs}
        assert "amr-gene-detection" in iwc_ids

    def test_compatible_excludes_unrelated_lineage(self, lineage_catalog):
        # Yeast (559292) is a fungus; Bacteria (2) is not in its lineage, so
        # the Bacteria-targeted AMR workflow should not be returned.
        wfs = lineage_catalog.get_compatible_workflows(
            ["HAPLOID"], taxonomy_id="559292"
        )
        iwc_ids = {w["iwc_id"] for w in wfs}
        assert "amr-gene-detection" not in iwc_ids

    def test_check_compatible_with_descendant_assembly(self, lineage_catalog):
        result = lineage_catalog.check_workflow_assembly_compatibility(
            "amr-gene-detection", "GCF_000005845.2"
        )
        assert result["compatible"] is True
        assert result["issues"] == []

    def test_check_incompatible_with_unrelated_assembly(self, lineage_catalog):
        result = lineage_catalog.check_workflow_assembly_compatibility(
            "amr-gene-detection", "GCF_000146045.2"
        )
        assert result["compatible"] is False
        assert any("taxonom" in issue.lower() for issue in result["issues"])

    def test_ancestor_index_excludes_descendants(self, lineage_catalog):
        # Bacteria (2) is an ancestor of E. coli (562). The lineage index for an
        # ancestor must not pull in its descendants, or a workflow targeting a
        # descendant taxon would wrongly match a higher-rank organism.
        assert "562" not in lineage_catalog._lineage_by_tax_id.get("2", set())
        # A workflow for E. coli (562) does not apply to a Bacteria (2) target...
        assert lineage_catalog._workflow_taxon_matches(562, "2") is False
        # ...but a Bacteria (2) workflow still applies to E. coli (562).
        assert lineage_catalog._workflow_taxon_matches(2, "562") is True


# ---------- Workflows listed under more than one category ----------


class TestSharedWorkflow:
    @pytest.fixture
    def shared_catalog(self, catalog_dir, shared_workflows):
        return CatalogData(catalog_dir(shared_workflows))

    def test_listed_once_in_compatible(self, shared_catalog):
        wfs = shared_catalog.get_compatible_workflows(["HAPLOID"])
        matches = [w for w in wfs if w["iwc_id"] == "varcall-haploid"]
        assert len(matches) == 1
        assert matches[0]["category"] == "Transcriptomics"
        assert matches[0]["categories"] == ["Transcriptomics", "Variant Calling"]

    def test_details_carries_every_category(self, shared_catalog):
        details = shared_catalog.get_workflow_details("varcall-haploid")
        assert details["category"] == "Transcriptomics"
        assert details["categories"] == ["Transcriptomics", "Variant Calling"]

    def test_listed_under_each_category(self, shared_catalog):
        for key, name in [
            ("TRANSCRIPTOMICS", "Transcriptomics"),
            ("VARIANT_CALLING", "Variant Calling"),
        ]:
            wfs = shared_catalog.get_workflows_in_category(key)
            by_id = {w["iwc_id"]: w["category"] for w in wfs}
            assert by_id["varcall-haploid"] == name

    def test_organism_scope_first_copy_is_skipped(
        self, catalog_dir, scope_split_workflows
    ):
        catalog = CatalogData(catalog_dir(scope_split_workflows))
        details = catalog.get_workflow_details("varcall-haploid")
        assert details["category"] == "Variant Calling"
        assert details["categories"] == ["Variant Calling"]
        compatible = catalog.get_compatible_workflows(["HAPLOID"])
        assert [
            w["categories"] for w in compatible if w["iwc_id"] == "varcall-haploid"
        ] == [["Variant Calling"]]

    def test_workflows_without_iwc_id_are_not_collapsed(self, catalog_dir):
        workflows = copy.deepcopy(SAMPLE_WORKFLOWS)
        for wf in workflows[0]["workflows"] + workflows[1]["workflows"]:
            wf.pop("iwcId", None)
        catalog = CatalogData(catalog_dir(workflows))
        # No id means it can't be de-duplicated or looked up, so it isn't indexed
        # -- but one missing id must not swallow the others.
        assert catalog.get_compatible_workflows(["HAPLOID"]) == []


# ---------- Assembly display names & optional pangenomes overlay ----------


class TestAssemblyDisplayNames:
    @staticmethod
    def _write_catalog(tmp_path, assemblies, pangenomes=None):
        (tmp_path / "organisms.json").write_text("[]")
        (tmp_path / "workflows.json").write_text("[]")
        (tmp_path / "assemblies.json").write_text(json.dumps(assemblies))
        if pangenomes is not None:
            raw = pangenomes if isinstance(pangenomes, str) else json.dumps(pangenomes)
            (tmp_path / "pangenomes.json").write_text(raw)
        return McpCatalogData(str(tmp_path))

    def test_strain_name_without_pangenomes_file(self, tmp_path):
        cat = self._write_catalog(
            tmp_path,
            [
                {"accession": "GCF_000002415.2", "strainName": "Salvador I"},
                {"accession": "GCA_000000015.1", "strainName": None},
                {"accession": "GCA_000000025.1", "strainName": "   "},
            ],
        )
        assert cat.get_assembly_display_names(
            ["GCF_000002415.2", "GCA_000000015.1", "GCA_000000025.1", "GCF_999999999.1"]
        ) == {"GCF_000002415.2": "Salvador I"}

    def test_pangenome_overrides_and_preserves_strain_when_blank(self, tmp_path):
        cat = self._write_catalog(
            tmp_path,
            [
                {"accession": "GCA_1.1", "strainName": "Raw Strain"},
                {"accession": "GCA_2.1", "strainName": "Keep Me"},
                {"accession": "GCA_3.1", "strainName": "Also Keep"},
            ],
            pangenomes=[
                {
                    "speciesTaxonomyId": "5855",
                    "members": [
                        {"accession": "GCA_1.1", "name": "PvP01"},
                        {"accession": "GCA_2.1", "name": "   "},
                        {"accession": "GCA_3.1", "name": None},
                        {"accession": "GCA_4.1", "name": "Pangenome Only"},
                    ],
                },
            ],
        )
        assert cat.get_assembly_display_names(
            ["GCA_1.1", "GCA_2.1", "GCA_3.1", "GCA_4.1", "GCA_5.1"]
        ) == {
            "GCA_1.1": "PvP01",
            "GCA_2.1": "Keep Me",
            "GCA_3.1": "Also Keep",
            "GCA_4.1": "Pangenome Only",
        }

    @pytest.mark.parametrize(
        "bad_pangenomes, exc_type",
        [
            ("not valid json", json.JSONDecodeError),
            ({"pangenomes": []}, ValueError),
            (["not-a-dict"], TypeError),
            ([{"members": None}], TypeError),
            ([{"speciesTaxonomyId": "5855"}], KeyError),
            ([{"members": [{"accession": "GCA_1.1"}]}], KeyError),
            ([{"members": ["not-a-dict"]}], TypeError),
        ],
    )
    def test_malformed_pangenomes_overlay_raises(
        self, tmp_path, bad_pangenomes, exc_type
    ):
        with pytest.raises(exc_type):
            self._write_catalog(
                tmp_path,
                [{"accession": "GCF_000002415.2", "strainName": "Salvador I"}],
                pangenomes=bad_pangenomes,
            )

    def test_shipped_catalog_pangenomes_resolve(self):
        catalog_output = Path(__file__).resolve().parents[3] / "catalog" / "output"
        if not (catalog_output / "pangenomes.json").exists():
            pytest.skip("shipped catalog/output/pangenomes.json not present")
        cat = McpCatalogData(str(catalog_output))
        assert cat.get_assembly_display_names(
            ["GCA_900093555.2", "GCA_000002415.2", "GCF_000002415.2"]
        ) == {
            "GCA_900093555.2": "PvP01",
            "GCA_000002415.2": "Sal-I",
            "GCF_000002415.2": "Salvador I",
        }


# ---------- Assembly genus and species ----------


class TestAssemblyTaxa:
    def test_leaves_out_assemblies_without_a_species(self, tmp_path):
        assemblies = [
            {
                "accession": "GCF_000002765.6",
                "taxonomicLevelGenus": "Plasmodium",
                "taxonomicLevelSpecies": "Plasmodium falciparum",
            },
            {
                "accession": "GCF_000859305.1",
                "taxonomicLevelSpecies": "Small anellovirus",
            },
            {"accession": "GCA_NO_SPECIES.1", "taxonomicLevelGenus": "Plasmodium"},
        ]
        cat = TestAssemblyDisplayNames._write_catalog(tmp_path, assemblies)
        accessions = [a["accession"] for a in assemblies] + ["GCA_ABSENT.1"]
        assert cat.taxa_by_accession(accessions) == {
            "GCF_000002765.6": AssemblyTaxa("Plasmodium", "Plasmodium falciparum"),
            "GCF_000859305.1": AssemblyTaxa(None, "Small anellovirus"),
        }
