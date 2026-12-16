from typing import Any, Iterator

import dlt
import duckdb
import requests
from pydantic import BaseModel
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .common import LoadDestinationParams

DATASET_REPORT_URL = "https://api.ncbi.nlm.nih.gov/datasets/v2/genome/dataset_report"
# Include old or suppressed assemblies.
DATASET_REPORT_FILTERS = {"assembly_version": "all_assemblies"}
# The most accessions in one request. A versioned accession has at most one
# report, and NCBI's largest page is 1000, so a batch's reports fit in one page.
BATCH_SIZE = 1000
# Seconds to connect, and to wait for a response.
TIMEOUT = (10, 120)


class NcbiGenomeAnnotationInfo(BaseModel):
    status: str | None = None


class NcbiGenomeBiosample(BaseModel):
    geo_loc_name: str | None = None


class NcbiGenomeAssemblyInfo(BaseModel):
    assembly_level: str
    assembly_name: str | None = None
    assembly_status: str | None = None
    biosample: NcbiGenomeBiosample | None = None
    refseq_category: str | None = None
    release_date: str


class NcbiGenomeAssemblyStats(BaseModel):
    gc_percent: float | None = None
    genome_coverage: str | None = None
    number_of_scaffolds: int | None = None
    scaffold_l50: int | None = None
    scaffold_n50: int | None = None
    total_number_of_chromosomes: int | None = None
    total_sequence_length: int


class NcbiGenomeOrganism(BaseModel):
    infraspecific_names: dict[str, str] | None = None
    tax_id: int


class NcbiGenome(BaseModel):
    accession: str
    annotation_info: NcbiGenomeAnnotationInfo | None = None
    assembly_info: NcbiGenomeAssemblyInfo
    assembly_stats: NcbiGenomeAssemblyStats
    current_accession: str | None = None
    organism: NcbiGenomeOrganism
    paired_accession: str | None = None


def _retrying_session() -> requests.Session:
    """A session whose requests are retried when NCBI limits our rate, has a
    server error or can't be reached, waiting as long as Retry-After says, or
    longer each time."""
    retry = Retry(
        total=5,
        backoff_factor=2,
        status_forcelist=(429, 500, 502, 503, 504),
        # Retry POSTs too: a dataset report query changes nothing.
        allowed_methods=None,
        # Return the last response, for raise_for_status to describe.
        raise_on_status=False,
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


session = _retrying_session()


def post_dataset_report(body: dict[str, Any]) -> dict[str, Any]:
    """One page of NCBI's dataset reports for a query.

    Raises:
        requests.RequestException: The request failed, after any retries.
    """
    response = session.post(DATASET_REPORT_URL, json=body, timeout=TIMEOUT)
    response.raise_for_status()
    page: dict[str, Any] = response.json()
    return page


def batch_reports(accessions: list[str]) -> list[dict[str, Any]]:
    """NCBI's dataset reports for a batch of at most BATCH_SIZE accessions,
    leaving out those NCBI has none for or reports errors for."""
    body = {
        "accessions": accessions,
        "filters": DATASET_REPORT_FILTERS,
        "page_size": BATCH_SIZE,
    }
    reports: list[dict[str, Any]] = []
    while True:
        page = post_dataset_report(body)
        reports.extend(page.get("reports", []))
        total = page.get("total_count", 0)
        token = page.get("next_page_token")
        # NCBI gives a page token even after the last page that has reports, so
        # stop once there are as many as the total, or a page has none.
        if not token or not page.get("reports") or len(reports) >= total:
            break
        body = {**body, "page_token": token}
    if len(reports) < total:
        print(f"Warning: NCBI counted {total} reports, but gave {len(reports)}")
    for report in reports:
        if report.get("errors"):
            print(
                f"Warning: Skipping {report.get('accession')}'s report,"
                f" which has errors: {report['errors']}"
            )
    return [report for report in reports if not report.get("errors")]


def fetch_genome_reports(accessions: list[str]) -> Iterator[dict[str, Any]]:
    """NCBI's dataset reports for the assemblies, requested in batches."""
    for start in range(0, len(accessions), BATCH_SIZE):
        batch = accessions[start : start + BATCH_SIZE]
        end = start + len(batch)
        print(
            f"Requesting reports for accessions {start + 1}-{end} of {len(accessions)}"
        )
        yield from batch_reports(batch)


@dlt.resource(
    name="genomes",
    write_disposition="replace",
    schema_contract={"data_type": "freeze"},
    columns=NcbiGenome,
)
def ncbi_genomes(accessions: list[str]):
    yield from fetch_genome_reports(accessions)


@dlt.source
def ncbi_api_data(*, assembly_accessions: list[str]):
    return [ncbi_genomes(assembly_accessions)]


def load_ncbi_api_data(dest: LoadDestinationParams):
    with duckdb.connect(dest.get_db_path()) as con:
        # Query a list of unique accessions and select the list from the first item of the first row
        accessions = con.query(
            "select list(distinct accession order by accession) from catalog_source.assemblies"
        ).fetchall()[0][0]
        pipeline = dlt.pipeline(
            pipeline_name=dest.get_dlt_pipeline_name("ncbi_api"),
            destination=dlt.destinations.duckdb(con),
            dataset_name="ncbi_api",
        )
        pipeline.run(ncbi_api_data(assembly_accessions=accessions))
