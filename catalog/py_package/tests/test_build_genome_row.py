import json

import pandas as pd
from catalog_build.build import get_genomes_df
from catalog_build.load.ncbi_api import NcbiGenome

JSON_COLUMNS = ["annotation_info", "assembly_info", "assembly_stats", "organism"]


def report(
    infraspecific_names: dict | None = None,
    assembly_name: str | None = "ASM1484367v1",
    biosample: dict | None = None,
) -> dict:
    """An NCBI Datasets genome report, cut to the fields the build reads."""
    return {
        "accession": "GCA_014843675.1",
        "assembly_info": {
            "assembly_level": "Scaffold",
            "assembly_name": assembly_name,
            "biosample": biosample,
            "release_date": "2020-10-05",
        },
        "assembly_stats": {"total_sequence_length": 29000000},
        "organism": {"infraspecific_names": infraspecific_names, "tax_id": 5855},
    }


def genome_row(source: dict) -> dict:
    # As loaded: dlt keeps the model's fields and stores nested objects as JSON.
    loaded = NcbiGenome.model_validate(source).model_dump()
    for column in JSON_COLUMNS:
        loaded[column] = None if loaded[column] is None else json.dumps(loaded[column])
    row: dict = get_genomes_df(pd.DataFrame([loaded])).iloc[0].to_dict()
    return row


def test_isolate_without_strain():
    row = genome_row(report(infraspecific_names={"isolate": "NB45"}))
    assert row["isolate"] == "NB45"
    assert row["strain"] is None


def test_strain_and_isolate():
    row = genome_row(report(infraspecific_names={"strain": "Sal-1", "isolate": "NB45"}))
    assert (row["strain"], row["isolate"]) == ("Sal-1", "NB45")


def test_assembly_name_and_collection_location_as_written():
    row = genome_row(
        report(assembly_name="PvT01", biosample={"geo_loc_name": "China:NaBang"})
    )
    assert row["assemblyName"] == "PvT01"
    assert row["collectionLocation"] == "China:NaBang"


def test_no_names_and_no_biosample_give_nulls():
    row = genome_row(report(assembly_name=None))
    assert [
        row["strain"],
        row["isolate"],
        row["assemblyName"],
        row["collectionLocation"],
    ] == [None, None, None, None]


def test_biosample_without_location():
    row = genome_row(report(biosample={}))
    assert row["collectionLocation"] is None
