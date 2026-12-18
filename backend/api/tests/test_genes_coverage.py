"""Tests for what the gene data covers (/api/v1/genes/coverage)."""

import json
from pathlib import Path

import pytest

from app.services.catalog_data import CatalogData
from app.services.gene_catalog import GeneCatalogService
from app.services.gene_coverage import MissingTaxa, SpeciesInTwoGenera
from tests.genes_helpers import make_client

GENE_CATALOG_DIR = Path(__file__).parent / "data" / "gene_catalog"


def catalog_assemblies():
    return json.loads((GENE_CATALOG_DIR / "assemblies.json").read_text())


def write_catalog(tmp_path, assemblies):
    (tmp_path / "assemblies.json").write_text(json.dumps(assemblies))
    for name in ("organisms", "workflows"):
        (tmp_path / f"{name}.json").write_text("[]")
    return CatalogData(str(tmp_path))


def catalog_without(tmp_path, accession, field=None):
    """The test catalog, less one assembly, or less one field of it."""
    assemblies = catalog_assemblies()
    if field is None:
        assemblies = [a for a in assemblies if a["accession"] != accession]
    else:
        for a in assemblies:
            if a["accession"] == accession:
                del a[field]
    return write_catalog(tmp_path, assemblies)


def test_coverage_counts_the_snapshot_by_genus_and_species(four_assembly_client):
    response = four_assembly_client.get("/api/v1/genes/coverage")
    assert response.status_code == 200, response.text
    body = response.json()
    del body["snapshot"]
    assert body == {
        "assemblyCount": 4,
        "speciesCount": 3,
        "genusCount": 2,
        "geneCount": 21,
        "genera": [
            {
                "name": "Betacoronavirus",
                "speciesCount": 1,
                "assemblyCount": 1,
                "geneCount": 1,
            },
            {
                "name": "Plasmodium",
                "speciesCount": 2,
                "assemblyCount": 3,
                "geneCount": 20,
            },
        ],
        "species": [
            {
                "name": "Betacoronavirus pandemicum",
                "genus": "Betacoronavirus",
                "assemblyCount": 1,
                "geneCount": 1,
            },
            {
                "name": "Plasmodium falciparum",
                "genus": "Plasmodium",
                "assemblyCount": 2,
                "geneCount": 18,
            },
            {
                "name": "Plasmodium vivax",
                "genus": "Plasmodium",
                "assemblyCount": 1,
                "geneCount": 2,
            },
        ],
    }


def test_coverage_is_503_without_gene_data(tmp_path):
    service = GeneCatalogService.local(str(tmp_path / "missing.duckdb"), "")
    response = make_client(service).get("/api/v1/genes/coverage")
    assert response.status_code == 503


def test_a_species_in_no_genus_is_counted_in_no_genus(tmp_path, four_assembly):
    catalog = catalog_without(tmp_path, "GCF_009858895.2", "taxonomicLevelGenus")
    body = make_client(four_assembly, catalog=catalog).get("/api/v1/genes/coverage")
    body = body.json()
    assert (body["speciesCount"], body["genusCount"]) == (3, 1)
    assert [g["name"] for g in body["genera"]] == ["Plasmodium"]
    assert body["species"][0] == {
        "name": "Betacoronavirus pandemicum",
        "genus": None,
        "assemblyCount": 1,
        "geneCount": 1,
    }


@pytest.mark.parametrize(
    "limit, found",
    [
        ({"genus": "Betacoronavirus"}, 0),
        ({"species": "Betacoronavirus pandemicum"}, 1),
        ({"species": "Plasmodium vivax"}, 1),
    ],
)
def test_a_species_in_no_genus_is_found_by_species_alone(
    tmp_path, four_assembly, limit, found
):
    catalog = catalog_without(tmp_path, "GCF_009858895.2", "taxonomicLevelGenus")
    client = make_client(four_assembly, catalog=catalog)
    params = {"q": "taxonword", "limit": 50, **limit}
    body = client.get("/api/v1/genes/search", params=params).json()
    assert body["assemblyCount"] == found


@pytest.mark.parametrize(
    "path, params",
    [
        ("/api/v1/genes/coverage", {}),
        ("/api/v1/genes/search", {"q": "taxonword", "genus": "Plasmodium"}),
    ],
)
def test_an_assembly_the_catalog_lacks_is_an_error(
    tmp_path, four_assembly, path, params
):
    client = make_client(
        four_assembly, catalog=catalog_without(tmp_path, "GCF_009858895.2")
    )
    with pytest.raises(MissingTaxa, match="GCF_009858895.2"):
        client.get(path, params=params)


@pytest.mark.parametrize(
    "path, params",
    [
        ("/api/v1/genes/coverage", {}),
        ("/api/v1/genes/search", {"q": "taxonword", "genus": "Plasmodium"}),
    ],
)
@pytest.mark.parametrize("second_genus", ["Laverania", None])
def test_a_species_in_two_genera_is_an_error(
    tmp_path, four_assembly, path, params, second_genus
):
    assemblies = catalog_assemblies()
    for a in assemblies:
        if a["accession"] == "GCA_TEST_PF.1":
            a["taxonomicLevelGenus"] = second_genus
    client = make_client(four_assembly, catalog=write_catalog(tmp_path, assemblies))
    with pytest.raises(SpeciesInTwoGenera, match="Plasmodium falciparum two genera"):
        client.get(path, params=params)
