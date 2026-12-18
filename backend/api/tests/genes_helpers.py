"""Helpers for the gene API's tests, shared by their modules and conftest.py."""

import csv
import shutil
from pathlib import Path
from typing import Optional

import duckdb
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import genes
from app.core.dependencies import (
    get_bionym_graphs,
    get_catalog_data,
    get_gene_catalog_service,
)
from app.services.bionym_graphs import BionymGraphStore
from app.services.catalog_data import CatalogData
from app.services.gene_catalog import GeneCatalogService

# Sixteen of 3D7's genes and SARS-CoV-2's ORF1ab, exported from a snapshot as
# text so the fixture can be reviewed. scripts/export_test_gene_snapshot.py
# writes it, and lists the genes and what each is there to test.
GENE_SNAPSHOT_EXPORT = Path(__file__).parent / "data" / "gene_snapshot"

# The test snapshot's build ID, read from its export rather than from a
# service, so a test of a service's health doesn't compare it with itself.
with open(GENE_SNAPSHOT_EXPORT / "snapshot.csv", newline="") as _f:
    BUILD_ID = next(csv.DictReader(_f))["build_id"]


# The catalog's genus and species for the test snapshot's two assemblies and
# the two FOUR_ASSEMBLIES_SQL adds.
GENE_CATALOG = CatalogData(str(Path(__file__).parent / "data" / "gene_catalog"))

# Adds a second P. falciparum assembly (GCA_TEST_PF.1) and P. vivax P01, two
# genes each, so the snapshot has 4 assemblies of 3 species in 2 genera. Its
# search terms, each of rank 4 (product word) unless given:
# - turnword: AMA1 and RPT5 in 3D7, and both P01 genes.
# - taxonword: AMA1, ORF1ab, and one gene of each new assembly.
# - bettername: both P01 genes' exact name (rank 0); betternameplus, a 3D7
#   gene's name it is the start of.
FOUR_ASSEMBLIES_SQL = """
INSERT INTO assembly VALUES
    ('GCA_TEST_PF.1', 'Plasmodium falciparum Test', '99999', '5833', false, NULL),
    ('GCA_900093555.2', 'Plasmodium vivax', '5855', '5855', false, NULL);
INSERT INTO gene
SELECT uuid(), (SELECT min(asv_id) FROM annotation_set_version), true, true,
       accession, locus_tag, NULL, NULL,
       'protein_coding', NULL, 'chr', 1, 2, '+'
FROM (VALUES
    ('GCA_TEST_PF.1', 'PFTEST_01'), ('GCA_TEST_PF.1', 'PFTEST_02'),
    ('GCA_900093555.2', 'PVP01_01'), ('GCA_900093555.2', 'PVP01_02')
) AS t(accession, locus_tag);
INSERT INTO search_term
SELECT t.term, t.type, g.gene_uid, t.term, g.assembly_accession,
       NULL, t.type_rank
FROM (VALUES
    ('turnword', 'protein_product', 4, 'PF3D7_1133400'),
    ('turnword', 'protein_product', 4, 'PF3D7_1130400'),
    ('turnword', 'protein_product', 4, 'PVP01_01'),
    ('turnword', 'protein_product', 4, 'PVP01_02'),
    ('taxonword', 'protein_product', 4, 'PF3D7_1133400'),
    ('taxonword', 'protein_product', 4, 'GU280_gp01'),
    ('taxonword', 'protein_product', 4, 'PFTEST_01'),
    ('taxonword', 'protein_product', 4, 'PVP01_01'),
    ('bettername', 'name', 0, 'PVP01_01'),
    ('bettername', 'name', 0, 'PVP01_02'),
    ('betternameplus', 'name', 0, 'PF3D7_1133400')
) AS t(term, type, type_rank, locus_tag)
JOIN gene g ON g.locus_tag = t.locus_tag AND g.latest;
"""


def make_client(
    service: Optional[GeneCatalogService] = None,
    graphs: Optional[BionymGraphStore] = None,
    catalog: CatalogData = GENE_CATALOG,
) -> TestClient:
    """A client for the gene routes, serving the given gene snapshot, BioNym
    graphs and catalog in place of the app's own."""
    app = FastAPI()
    app.include_router(genes.router, prefix="/api/v1/genes")
    app.dependency_overrides[get_catalog_data] = lambda: catalog
    if service is not None:
        app.dependency_overrides[get_gene_catalog_service] = lambda: service
    if graphs is not None:
        app.dependency_overrides[get_bionym_graphs] = lambda: graphs
    return TestClient(app)


def altered_snapshot(tmp_path, snapshot_path, sql: str) -> GeneCatalogService:
    """A service over a copy of the test snapshot, changed by sql."""
    path = tmp_path / "genes.duckdb"
    shutil.copy(snapshot_path, path)
    with duckdb.connect(str(path)) as con:
        con.execute(sql)
    return GeneCatalogService.local(str(path), "")
