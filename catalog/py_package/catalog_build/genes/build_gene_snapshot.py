"""Write a gene snapshot: one DuckDB file holding the tables the gene API reads.

    uv run python -m catalog_build.genes.build_gene_snapshot --out genes.duckdb

(run from the repository root). The assemblies are those listed in
catalog/source/gene-sources.yml, or in the file --sources names.

Each GFF3 is checked against NCBI's GTF of the same annotation, beside it,
with check_against_ncbi_gtf, and any difference rejects the assembly. So does
coding DNA, also beside it, that isn't for the same genes and proteins. If one
assembly is rejected, nothing is written and the old file stays. Each assembly
is written to a staging file as it is read, so only one assembly's rows are
held in memory. With --downloads, NCBI's files are kept and reused (keep_file).

A stand-in for the real build (#1904): it reads NCBI's GFF3s straight from
the publisher, not from the provenance database, so the file holds one
annotation set version of each assembly, and the columns the provenance
database will fill are null. Two shortcuts follow from that:

  * The annotation set version is named from the file's sha256. The real
    build identifies a version by its genes (core hash and content hash), so a
    file rewritten with the same genes keeps its version; here the hashes are
    null, and a rewritten file would get a new name.
  * Gene UIDs are UUID5s of the assembly accession and the gene row's GFF3
    `ID`, so they are the same on every run, but only while NCBI keeps the
    gene's row ID. Real gene UIDs come from the provenance database.
"""

import argparse
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import string
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import duckdb
import pandas as pd
import requests
import yaml

from ..generated_schema.schema import GeneSource, GeneSources
from .check_against_ncbi_gtf import (
    compare_files,
    describe,
    gtf_next_to,
    is_url,
    open_source,
    read_ncbi_gtf,
    text_lines,
)
from .ncbi_cds import cds_next_to, longest_coding_dna, read_ncbi_cds
from .ncbi_gff3 import Annotation, ProteinPiece, read_ncbi_gff3
from .ncbi_release import Release, find_release, md5checksums_next_to

SCHEMA_VERSION = 6

# DuckDB's zstd compression needs the storage format of 1.2 or later. In an older
# one, the default, it stores the column uncompressed, without an error.
STORAGE_VERSION = "v1.2.0"

# Past it, DuckDB spills to `<file>.tmp` beside the file it writes. Without it,
# DuckDB may take 80% of the machine's memory, and sorts each table in memory.
MEMORY_LIMIT = "2GB"

GENE_UID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://brc-analytics.org/genes")

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_CATALOG = REPO_ROOT / "catalog" / "output" / "assemblies.json"
DEFAULT_SOURCES = REPO_ROOT / "catalog" / "source" / "gene-sources.yml"

PUBLISHERS = {
    "GCF": ("NCBI RefSeq", "ncbi-refseq"),
    "GCA": ("NCBI GenBank", "ncbi-genbank"),
}

# Accessions whose version is matched with or without its `.N`.
VERSIONED_ALIAS_TYPES = {"transcript_id", "protein_accession"}

# Aliases that are a gene's own IDs, ranked above its other aliases in search.
OWN_ALIAS_TYPES = {"locus_tag", "name"}

# Words of a product too common to search by; so are words of 1 or 2 characters.
PRODUCT_STOP_WORDS = frozenset(
    {"putative", "protein", "of", "the", "and", "family", "domain", "like"}
)
MIN_PRODUCT_WORD_LENGTH = 3

# search_term.type_rank: how good a match on each kind of term is, lowest
# best. Search ranks a term the gene's word only starts 2 below the same term
# matched whole, so a product word ranks after every alias match.
TYPE_RANK_OWN_ALIAS = 0
TYPE_RANK_OTHER_ALIAS = 1
TYPE_RANK_PRODUCT_WORD = 4

# Tables written in an order of their own. The rest are sorted by gene UID
# when they have one, so a lookup by gene reads one row group; search_term is
# sorted by term, so a prefix of a term is a range of rows.
TABLE_ORDER = {"search_term": "term, type, gene_uid"}

SCHEMA = """
CREATE TABLE snapshot (
    build_id VARCHAR PRIMARY KEY,
    schema_version INTEGER NOT NULL,
    "update" INTEGER,
    built_at TIMESTAMP NOT NULL,
    gene_sources_commit VARCHAR,
    code_commit VARCHAR,
    check_report JSON,
    -- The rules search_term's product words were made by, so search can drop
    -- the words of a query that are never terms: product words shorter than
    -- search_min_word_length, and search_stop_words.
    search_stop_words VARCHAR[] NOT NULL,
    search_min_word_length INTEGER NOT NULL
);

CREATE TABLE assembly (
    accession VARCHAR PRIMARY KEY,
    organism_name VARCHAR NOT NULL,
    taxonomy_id VARCHAR NOT NULL,
    species_taxonomy_id VARCHAR,
    is_ref BOOLEAN NOT NULL,
    ucsc_browser_url VARCHAR
);

CREATE TABLE annotation_set_version (
    asv_id VARCHAR PRIMARY KEY,
    assembly_accession VARCHAR NOT NULL REFERENCES assembly (accession),
    publisher VARCHAR NOT NULL,
    provider VARCHAR,
    release_label VARCHAR,
    release_date DATE,
    genes_as_of DATE,
    version INTEGER NOT NULL,
    core_hash VARCHAR,
    content_hash VARCHAR,
    publisher_file_sha256 VARCHAR NOT NULL,
    first_seen TIMESTAMP NOT NULL,
    latest BOOLEAN NOT NULL
);

CREATE TABLE annotation_file_version (
    sha256 VARCHAR PRIMARY KEY,
    md5 VARCHAR NOT NULL,
    sha256_uncompressed VARCHAR NOT NULL,
    md5_uncompressed VARCHAR NOT NULL,
    size BIGINT NOT NULL,
    url VARCHAR NOT NULL,
    retrieved_at TIMESTAMP NOT NULL,
    archive_key VARCHAR,
    asv_id VARCHAR NOT NULL REFERENCES annotation_set_version (asv_id)
);

CREATE TABLE gene (
    gene_uid UUID NOT NULL,
    asv_id VARCHAR NOT NULL REFERENCES annotation_set_version (asv_id),
    present BOOLEAN NOT NULL,
    latest BOOLEAN NOT NULL,
    assembly_accession VARCHAR NOT NULL REFERENCES assembly (accession),
    locus_tag VARCHAR,
    name VARCHAR,
    symbol VARCHAR,
    biotype VARCHAR,
    -- NCBI's note, 'nonfunctional due to frameshift' or 'frameshift', when it
    -- is the only one on a gene with no transcript or coding sequence; else null.
    frameshift_note VARCHAR,
    seq_name VARCHAR NOT NULL,
    start BIGINT NOT NULL,
    "end" BIGINT NOT NULL,
    strand VARCHAR NOT NULL,
    PRIMARY KEY (gene_uid, asv_id)
);

CREATE TABLE transcript (
    gene_uid UUID NOT NULL,
    asv_id VARCHAR NOT NULL,
    gff3_row_id VARCHAR NOT NULL,
    transcript_id VARCHAR,
    transcript_product VARCHAR,
    protein_accession VARCHAR,
    protein_product VARCHAR,
    biotype VARCHAR,
    seq_name VARCHAR NOT NULL,
    start BIGINT NOT NULL,
    "end" BIGINT NOT NULL,
    strand VARCHAR NOT NULL,
    latest BOOLEAN NOT NULL,
    PRIMARY KEY (gene_uid, asv_id, gff3_row_id),
    FOREIGN KEY (gene_uid, asv_id) REFERENCES gene (gene_uid, asv_id)
);

-- The CDS features straight under a gene that has no transcripts.
CREATE TABLE coding_sequence (
    gene_uid UUID NOT NULL,
    asv_id VARCHAR NOT NULL,
    gff3_row_id VARCHAR NOT NULL,
    protein_accession VARCHAR,
    protein_product VARCHAR,
    latest BOOLEAN NOT NULL,
    PRIMARY KEY (gene_uid, asv_id, gff3_row_id),
    FOREIGN KEY (gene_uid, asv_id) REFERENCES gene (gene_uid, asv_id)
);

-- The proteins cut from a transcript's or coding sequence's protein, which
-- cut_from_row_id names by its GFF3 row ID. A CDS under several transcripts
-- gives its pieces to each.
CREATE TABLE protein_piece (
    gene_uid UUID NOT NULL,
    asv_id VARCHAR NOT NULL,
    cut_from_row_id VARCHAR NOT NULL,
    gff3_row_id VARCHAR NOT NULL,
    protein_accession VARCHAR,
    product VARCHAR,
    note VARCHAR,
    seq_name VARCHAR NOT NULL,
    start BIGINT NOT NULL,
    "end" BIGINT NOT NULL,
    strand VARCHAR NOT NULL,
    latest BOOLEAN NOT NULL,
    PRIMARY KEY (gene_uid, asv_id, cut_from_row_id, gff3_row_id),
    FOREIGN KEY (gene_uid, asv_id) REFERENCES gene (gene_uid, asv_id)
);

-- Each gene's longest coding sequence, as NCBI writes it; none for a gene with
-- no coding sequence. `bases` is its length, so that reading it doesn't
-- decompress the DNA.
CREATE TABLE coding_dna (
    gene_uid UUID NOT NULL,
    asv_id VARCHAR NOT NULL,
    bases INTEGER NOT NULL,
    dna VARCHAR NOT NULL USING COMPRESSION zstd,
    latest BOOLEAN NOT NULL,
    PRIMARY KEY (gene_uid, asv_id),
    FOREIGN KEY (gene_uid, asv_id) REFERENCES gene (gene_uid, asv_id)
);

CREATE TABLE alt_id (
    value VARCHAR NOT NULL,
    type VARCHAR NOT NULL,
    gene_uid UUID NOT NULL,
    asv_id VARCHAR NOT NULL,
    value_lower VARCHAR NOT NULL,
    value_unversioned VARCHAR NOT NULL,
    publisher VARCHAR NOT NULL,
    via VARCHAR,
    latest BOOLEAN NOT NULL,
    PRIMARY KEY (value, type, gene_uid, asv_id),
    FOREIGN KEY (gene_uid, asv_id) REFERENCES gene (gene_uid, asv_id)
);

-- What gene search matches, one row per term, type and gene, from the latest
-- annotation set versions only: each alias (an accession also without its
-- version), and each word of the products of the gene's transcripts or coding
-- sequences. Sorted by term, so a prefix is a range of rows. No primary key,
-- even in the staging file where the build checks the others: its index would
-- be most of the table's size; search_term_rows keeps each row once.
CREATE TABLE search_term (
    term VARCHAR NOT NULL,
    type VARCHAR NOT NULL,
    gene_uid UUID NOT NULL,
    display VARCHAR NOT NULL,
    assembly_accession VARCHAR NOT NULL REFERENCES assembly (accession),
    species_taxonomy_id VARCHAR,
    type_rank INTEGER NOT NULL
);
"""

# In the order SCHEMA creates them, so each table's references exist before it.
TABLES = re.findall(r"CREATE TABLE (\w+)", SCHEMA)


def without_keys(schema: str) -> str:
    """The tables of `schema` with no primary or foreign keys, each key column
    still NOT NULL."""
    lines = [
        line
        for line in schema.splitlines()
        if not re.match(r"\s*(PRIMARY|FOREIGN) KEY \(", line)
    ]
    kept = "\n".join(
        re.sub(r" REFERENCES \w+ \(\w+\)", "", line).replace(
            " PRIMARY KEY", " NOT NULL"
        )
        for line in lines
    )
    return re.sub(r",(\n\);)", r"\1", kept)


# The published snapshot's tables: the build checks keys in its staging file, and
# nothing writes to the snapshot after, so their indexes would only add size.
PUBLISHED_SCHEMA = without_keys(SCHEMA)


@dataclass
class FileVersion:
    path: Path
    url: str
    sha256: str
    md5: str
    sha256_uncompressed: str
    md5_uncompressed: str
    size: int
    retrieved_at: datetime.datetime


def gene_uid(assembly_accession: str, gff3_row_id: str) -> uuid.UUID:
    return uuid.uuid5(GENE_UID_NAMESPACE, f"{assembly_accession}:{gff3_row_id}")


def _utc_second(time: datetime.datetime) -> datetime.datetime:
    return time.astimezone(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)


def _utc_now() -> datetime.datetime:
    return _utc_second(datetime.datetime.now(datetime.timezone.utc))


def _digests(fh: io.BufferedIOBase) -> Tuple[str, str]:
    sha256, md5 = hashlib.sha256(), hashlib.md5()
    for chunk in iter(lambda: fh.read(1 << 20), b""):
        sha256.update(chunk)
        md5.update(chunk)
    return sha256.hexdigest(), md5.hexdigest()


def _hash_file(path: Path, url: str) -> FileVersion:
    with open(path, "rb") as fh:
        sha256, md5 = _digests(fh)
    with open_source(str(path)) as fh:
        sha256_uncompressed, md5_uncompressed = _digests(fh)
    return FileVersion(
        path=path,
        url=url,
        sha256=sha256,
        md5=md5,
        sha256_uncompressed=sha256_uncompressed,
        md5_uncompressed=md5_uncompressed,
        size=path.stat().st_size,
        # When the file was downloaded: a kept file keeps its first download's.
        retrieved_at=_utc_second(
            datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.timezone.utc)
        ),
    )


def _save(url: str, path: Path) -> None:
    with requests.get(url, stream=True, timeout=120) as response:
        response.raise_for_status()
        # The raw bytes, so the file's checksums are the publisher's.
        with open(path, "wb") as fh:
            shutil.copyfileobj(response.raw, fh, 1 << 20)


def _download(source: str, workdir: Path) -> Path:
    """Download the file at a URL into `workdir`, or take a local path as is."""
    if not is_url(source):
        return Path(source)
    path = workdir / source.rsplit("/", 1)[-1]
    _save(source, path)
    return path


def keep_file(url: str, downloads: Path) -> Path:
    """The file at an NCBI URL, kept at `downloads/<its folder>/<its name>`,
    downloaded only if it isn't there yet."""
    folder, name = url.rsplit("/", 2)[-2:]
    path = downloads / folder / name
    if not path.exists():
        print(f"Downloading {url}")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Renamed only once complete, so a stopped download is never reused.
        partial = path.with_name(name + ".partial")
        _save(url, partial)
        os.replace(partial, path)
    return path


def keep_assembly_files(gff3: str, downloads: Path) -> str:
    """Keep the GFF3 at an NCBI URL, and the files that the build reads beside it
    (its GTF, coding DNA and md5checksums.txt), as keep_file does; the kept GFF3's
    path."""
    for beside in (gtf_next_to(gff3), cds_next_to(gff3), md5checksums_next_to(gff3)):
        keep_file(beside, downloads)
    return str(keep_file(gff3, downloads))


def fetch_file(source: str, workdir: Path) -> FileVersion:
    """Download the file at a URL, or take a local path as is, and hash it."""
    return _hash_file(_download(source, workdir), source)


def assembly_row(catalog_path: Path, accession: str) -> Dict[str, Any]:
    assemblies = json.loads(catalog_path.read_text(encoding="utf-8"))
    record = next((a for a in assemblies if a.get("accession") == accession), None)
    if record is None:
        raise ValueError(f"{accession} is not in the catalog ({catalog_path})")
    organism_name = (
        record.get("taxonomicLevelStrain")
        or record.get("taxonomicLevelIsolate")
        or record.get("taxonomicLevelSpecies")
    )
    return {
        "accession": accession,
        "organism_name": organism_name,
        "taxonomy_id": str(record["ncbiTaxonomyId"]),
        "species_taxonomy_id": record.get("speciesTaxonomyId"),
        "is_ref": record.get("isRef") == "Yes",
        "ucsc_browser_url": record.get("ucscBrowserUrl"),
    }


def _code_commit() -> Optional[str]:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def unversioned(value_lower: str, alias_type: str) -> str:
    """An alias without its `.N` version, if it is an accession that has one."""
    if alias_type in VERSIONED_ALIAS_TYPES:
        return re.sub(r"\.\d+$", "", value_lower)
    return value_lower


def product_words(product: str) -> List[str]:
    """The words of a product that find its gene, lowercased, each once.

    Words are split at whitespace and trimmed of punctuation; a word joined by
    hyphens or slashes is kept whole and as its parts, so "ATP-dependent"
    gives atp-dependent, atp and dependent.
    """
    words: List[str] = []
    for token in product.lower().split():
        token = token.strip(string.punctuation)
        words.append(token)
        words.extend(
            part.strip(string.punctuation) for part in re.split(r"[-/]", token)
        )
    return [
        word
        for word in dict.fromkeys(words)
        if len(word) >= MIN_PRODUCT_WORD_LENGTH and word not in PRODUCT_STOP_WORDS
    ]


def search_term_rows(
    uid: str,
    accession: str,
    species_taxonomy_id: Optional[str],
    aliases: List[Tuple[str, str]],
    products: List[Tuple[str, str]],
) -> List[Dict[str, Any]]:
    """A gene's search terms: its aliases and its products' words.

    `aliases` and `products` are (value, type) pairs. A term is kept once per
    type, with the first value it came from as its display. An accession is
    also a term without its version, so typing it without one is an exact
    match.
    """
    terms: Dict[Tuple[str, str], Tuple[str, int]] = {}
    for value, alias_type in aliases:
        rank = (
            TYPE_RANK_OWN_ALIAS
            if alias_type in OWN_ALIAS_TYPES
            else TYPE_RANK_OTHER_ALIAS
        )
        value_lower = value.lower()
        for term in dict.fromkeys([value_lower, unversioned(value_lower, alias_type)]):
            terms.setdefault((term, alias_type), (value, rank))
    for product, product_type in products:
        for word in product_words(product):
            terms.setdefault((word, product_type), (product, TYPE_RANK_PRODUCT_WORD))
    return [
        {
            "term": term,
            "type": term_type,
            "gene_uid": uid,
            "display": display,
            "assembly_accession": accession,
            "species_taxonomy_id": species_taxonomy_id,
            "type_rank": rank,
        }
        for (term, term_type), (display, rank) in terms.items()
    ]


def snapshot_row() -> Dict[str, Any]:
    """The snapshot table's one row."""
    built_at = _utc_now()
    return {
        "build_id": f"temp-{built_at:%Y-%m-%dT%H%M%SZ}",
        "schema_version": SCHEMA_VERSION,
        "update": None,
        "built_at": built_at,
        "gene_sources_commit": None,
        "code_commit": _code_commit(),
        "check_report": None,
        "search_stop_words": sorted(PRODUCT_STOP_WORDS),
        "search_min_word_length": MIN_PRODUCT_WORD_LENGTH,
    }


def file_version_row(file_version: FileVersion, asv_id: str) -> Dict[str, Any]:
    return {
        "sha256": file_version.sha256,
        "md5": file_version.md5,
        "sha256_uncompressed": file_version.sha256_uncompressed,
        "md5_uncompressed": file_version.md5_uncompressed,
        "size": file_version.size,
        "url": file_version.url,
        "retrieved_at": file_version.retrieved_at,
        "archive_key": None,
        "asv_id": asv_id,
    }


def coding_dna_rows(
    accession: str, asv_id: str, coding_dna: Dict[str, str]
) -> List[Dict[str, Any]]:
    """The rows of coding DNA given by each gene's GFF3 row ID."""
    return [
        {
            "gene_uid": str(gene_uid(accession, row_id)),
            "asv_id": asv_id,
            "bases": len(dna),
            "dna": dna,
            "latest": True,
        }
        for row_id, dna in coding_dna.items()
    ]


def protein_piece_rows(
    uid: str, asv_id: str, cut_from_row_id: str, pieces: List[ProteinPiece]
) -> List[Dict[str, Any]]:
    """The protein_piece rows of the pieces cut from one transcript's or coding
    sequence's protein."""
    return [
        {
            "gene_uid": uid,
            "asv_id": asv_id,
            "cut_from_row_id": cut_from_row_id,
            "gff3_row_id": piece.row_id,
            "protein_accession": piece.protein_accession,
            "product": piece.product,
            "note": piece.note,
            "seq_name": piece.location.seq_name,
            "start": piece.location.start,
            "end": piece.location.end,
            "strand": piece.location.strand,
            "latest": True,
        }
        for piece in pieces
    ]


def piece_terms(
    pieces: List[ProteinPiece],
    aliases: List[Tuple[Optional[str], str]],
    products: List[Tuple[str, str]],
) -> None:
    """Add pieces' accessions and products to a gene's, so a piece finds its gene
    as the gene's other proteins do."""
    for piece in pieces:
        aliases.append((piece.protein_accession, "protein_accession"))
        if piece.product:
            products.append((piece.product, "protein_product"))


def annotation_rows(
    annotation: Annotation,
    release: Release,
    accession: str,
    file_version: FileVersion,
    assembly: Dict[str, Any],
) -> Dict[str, List[Dict[str, Any]]]:
    """One assembly's rows of each table but snapshot and coding_dna, by table name."""
    publisher, publisher_slug = PUBLISHERS[accession[:3]]
    asv_id = f"{publisher_slug}-{accession}-{file_version.sha256[:8]}"
    rows: Dict[str, List[Dict[str, Any]]] = {
        "assembly": [assembly],
        "annotation_set_version": [
            {
                "asv_id": asv_id,
                "assembly_accession": accession,
                "publisher": publisher,
                "provider": release.provider,
                "release_label": release.label,
                "release_date": release.date,
                "genes_as_of": None,
                "version": 1,
                "core_hash": None,
                "content_hash": None,
                "publisher_file_sha256": file_version.sha256,
                "first_seen": file_version.retrieved_at,
                "latest": True,
            }
        ],
        "annotation_file_version": [file_version_row(file_version, asv_id)],
        "gene": [],
        "transcript": [],
        "coding_sequence": [],
        "protein_piece": [],
        "alt_id": [],
        "search_term": [],
    }
    for gene in annotation.genes:
        uid = str(gene_uid(accession, gene.row_id))
        rows["gene"].append(
            {
                "gene_uid": uid,
                "asv_id": asv_id,
                "present": True,
                "latest": True,
                "assembly_accession": accession,
                "locus_tag": gene.locus_tag,
                "name": gene.name,
                "symbol": gene.symbol,
                "biotype": gene.biotype,
                "frameshift_note": gene.frameshift_note,
                "seq_name": gene.location.seq_name,
                "start": gene.location.start,
                "end": gene.location.end,
                "strand": gene.location.strand,
            }
        )
        aliases: List[Tuple[Optional[str], str]] = [
            (gene.locus_tag, "locus_tag"),
            (gene.name, "name"),
            (gene.symbol, "symbol"),
            (gene.ncbi_gene_id, "ncbi_gene_id"),
        ]
        products: List[Tuple[str, str]] = []
        for transcript in gene.transcripts:
            rows["transcript"].append(
                {
                    "gene_uid": uid,
                    "asv_id": asv_id,
                    "gff3_row_id": transcript.row_id,
                    "transcript_id": transcript.transcript_id,
                    "transcript_product": transcript.transcript_product,
                    "protein_accession": transcript.protein_accession,
                    "protein_product": transcript.protein_product,
                    "biotype": transcript.biotype,
                    "seq_name": transcript.location.seq_name,
                    "start": transcript.location.start,
                    "end": transcript.location.end,
                    "strand": transcript.location.strand,
                    "latest": True,
                }
            )
            aliases.append((transcript.transcript_id, "transcript_id"))
            aliases.append((transcript.protein_accession, "protein_accession"))
            if transcript.transcript_product:
                products.append((transcript.transcript_product, "transcript_product"))
            if transcript.protein_product:
                products.append((transcript.protein_product, "protein_product"))
            rows["protein_piece"] += protein_piece_rows(
                uid, asv_id, transcript.row_id, transcript.protein_pieces
            )
            piece_terms(transcript.protein_pieces, aliases, products)
        for coding_sequence in gene.coding_sequences:
            rows["coding_sequence"].append(
                {
                    "gene_uid": uid,
                    "asv_id": asv_id,
                    "gff3_row_id": coding_sequence.row_id,
                    "protein_accession": coding_sequence.protein_accession,
                    "protein_product": coding_sequence.protein_product,
                    "latest": True,
                }
            )
            aliases.append((coding_sequence.protein_accession, "protein_accession"))
            if coding_sequence.protein_product:
                products.append((coding_sequence.protein_product, "protein_product"))
            rows["protein_piece"] += protein_piece_rows(
                uid, asv_id, coding_sequence.row_id, coding_sequence.protein_pieces
            )
            piece_terms(coding_sequence.protein_pieces, aliases, products)
        aliases.extend((tag, "old_locus_tag") for tag in gene.old_locus_tags)
        present_aliases = [(v, t) for v, t in dict.fromkeys(aliases) if v]
        for value, alias_type in present_aliases:
            value_lower = value.lower()
            rows["alt_id"].append(
                {
                    "value": value,
                    "type": alias_type,
                    "gene_uid": uid,
                    "asv_id": asv_id,
                    "value_lower": value_lower,
                    "value_unversioned": unversioned(value_lower, alias_type),
                    "publisher": publisher,
                    "via": None,
                    "latest": True,
                }
            )
        rows["search_term"].extend(
            search_term_rows(
                uid,
                accession,
                assembly["species_taxonomy_id"],
                present_aliases,
                products,
            )
        )
    return rows


def _connect(path: Path) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(
        str(path),
        config={
            "storage_compatibility_version": STORAGE_VERSION,
            "memory_limit": MEMORY_LIMIT,
        },
    )


def _insert_batch(
    con: duckdb.DuckDBPyConnection, batch: Dict[str, List[Dict[str, Any]]]
) -> None:
    """Insert one batch of rows, in one transaction."""
    con.execute("BEGIN TRANSACTION")
    # In order, so each table's references exist before it's filled.
    for table, table_rows in batch.items():
        if not table_rows:
            continue
        con.register("frame", pd.DataFrame(table_rows))
        columns = ", ".join(f'"{c}"' for c in table_rows[0])
        con.execute(f"INSERT INTO {table} ({columns}) SELECT {columns} FROM frame")
        con.unregister("frame")
    con.execute("COMMIT")


def _copy_in_order(staging: Path, out: Path) -> None:
    """Copy every table from `staging` to a new file at `out`, without keys
    (PUBLISHED_SCHEMA), each in its order: search terms by term, other tables
    by gene UID where they have one."""
    with _connect(out) as con:
        con.execute(PUBLISHED_SCHEMA)
        con.execute(f"ATTACH '{staging}' AS staging (READ_ONLY)")
        con.execute("BEGIN TRANSACTION")
        for table in TABLES:
            columns = con.table(f"staging.{table}").columns
            order = TABLE_ORDER.get(
                table, "gene_uid" if "gene_uid" in columns else None
            )
            order_by = f" ORDER BY {order}" if order else ""
            con.execute(f"INSERT INTO {table} SELECT * FROM staging.{table}{order_by}")
        con.execute("COMMIT")
        con.execute("CHECKPOINT")


def _remove_build_files(*paths: Path) -> None:
    for path in paths:
        path.unlink(missing_ok=True)
        # DuckDB's spill folder, which a killed build leaves behind.
        spill = path.with_name(path.name + ".tmp")
        if spill.exists():
            shutil.rmtree(spill)


def write_snapshot(
    batches: Iterable[Dict[str, List[Dict[str, Any]]]], out: Path
) -> None:
    """Write batches of rows to `out`, one batch at a time, replacing `out` only
    once every row is in.

    The staging file's tables declare their keys (but search_term's), so a
    duplicate key or a reference that doesn't resolve fails the build and
    leaves `out` as it was. `out` is written without keys (PUBLISHED_SCHEMA).
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = out.with_name(out.name + ".staging")
    partial = out.with_name(out.name + ".partial")
    try:
        # Left by a run that was stopped.
        _remove_build_files(staging, partial)
        with _connect(staging) as con:
            con.execute(SCHEMA)
            for batch in batches:
                _insert_batch(con, batch)
                # So the batch isn't held while the next one is read.
                del batch
        _copy_in_order(staging, partial)
        os.replace(partial, out)
    finally:
        _remove_build_files(staging, partial)


def out_path(value: str) -> Path:
    """The --out path, which the build puts in DuckDB's SQL, so it may hold only
    letters, digits, spaces and . _ - /.

    Raises:
        argparse.ArgumentTypeError: It holds anything else.
    """
    others = sorted(set(re.sub(r"[\w ./-]", "", value)))
    if others:
        raise argparse.ArgumentTypeError(
            f"{value!r} holds {' '.join(others)}: use only letters, digits, spaces"
            " and . _ - /"
        )
    return Path(value)


def read_sources(path: Path) -> List[GeneSource]:
    """The assemblies listed in a file such as catalog/source/gene-sources.yml.

    Raises:
        pydantic.ValidationError: The file isn't such a list, or is empty.
    """
    return GeneSources.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    ).gene_sources


def source_rows(
    source: GeneSource, catalog: Path, downloads: Optional[Path] = None
) -> Dict[str, List[Dict[str, Any]]]:
    """One assembly's rows of each table but snapshot, from NCBI's files, checked.

    With `downloads`, NCBI's files are read from there (keep_assembly_files).
    """
    accession, gff3 = source.accession, source.gff3
    assembly = assembly_row(catalog, accession)
    # The files are read from here; their URLs are recorded as NCBI's.
    read_from = gff3
    if downloads is not None and is_url(gff3):
        read_from = keep_assembly_files(gff3, downloads)
    with tempfile.TemporaryDirectory() as workdir:
        file_version = replace(fetch_file(read_from, Path(workdir)), url=gff3)
        annotation = read_ncbi_gff3(text_lines(str(file_version.path)))
    stated = annotation.header.genome_build_accession
    if stated is None:
        raise ValueError(
            "The GFF3 doesn't name its assembly (#!genome-build-accession)"
        )
    if stated != accession:
        raise ValueError(f"The GFF3 is for {stated}, not {accession}")
    release = find_release(accession, read_from, file_version.md5, annotation)
    gtf_annotation = read_ncbi_gtf(text_lines(gtf_next_to(read_from)))
    differences = compare_files(annotation, gtf_annotation)
    if differences:
        raise ValueError(
            f"{accession} rejected: its GFF3 and NCBI's GTF disagree\n"
            + "\n".join(describe(differences))
        )
    rows = annotation_rows(annotation, release, accession, file_version, assembly)
    asv_id = rows["annotation_set_version"][0]["asv_id"]
    with tempfile.TemporaryDirectory() as workdir:
        cds_version = replace(
            fetch_file(cds_next_to(read_from), Path(workdir)), url=cds_next_to(gff3)
        )
        records = read_ncbi_cds(text_lines(str(cds_version.path)))
    rows["annotation_file_version"].append(file_version_row(cds_version, asv_id))
    rows["coding_dna"] = coding_dna_rows(
        accession, asv_id, longest_coding_dna(annotation, records)
    )
    return rows


def _batches(
    sources: List[GeneSource], catalog: Path, downloads: Optional[Path]
) -> Iterator[Dict[str, List[Dict[str, Any]]]]:
    """The snapshot row, then each source's rows, read as each is asked for."""
    yield {"snapshot": [snapshot_row()]}
    for source in sources:
        try:
            batch = source_rows(source, catalog, downloads)
        except Exception as exc:
            exc.add_note(f"Nothing was written: {source.accession} can't be built")
            raise
        print(f"{source.accession}: {len(batch['gene']):,} genes")
        yield batch
        # So the batch isn't held while the next one is read.
        del batch


def table_counts(path: Path) -> Dict[str, int]:
    """Each table's rows in a snapshot."""
    with duckdb.connect(str(path), read_only=True) as con:
        return {table: len(con.table(table)) for table in TABLES}


def build_gene_snapshot(
    sources: List[GeneSource],
    out: Path,
    catalog: Path = DEFAULT_CATALOG,
    downloads: Optional[Path] = None,
) -> Dict[str, int]:
    """Build one snapshot of every source's genes, one source at a time, and
    count each table's rows.

    An error with one source stops the build, names its assembly in a note, and
    leaves `out` as it was.
    """
    write_snapshot(_batches(sources, catalog, downloads), out)
    return table_counts(out)


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="Write a gene snapshot from the NCBI GFF3s of a list of assemblies."
    )
    parser.add_argument(
        "--sources",
        type=Path,
        default=DEFAULT_SOURCES,
        help="The list: each assembly's accession and its GFF3's URL or local path"
        " (default: catalog/source/gene-sources.yml). NCBI's GTF and coding DNA"
        " (_cds_from_genomic.fna.gz) must be beside each GFF3. A local GFF3 that"
        " doesn't give its release needs NCBI's file name,"
        " and NCBI's md5checksums.txt beside it",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=out_path,
        help="DuckDB file to write. Its path may hold only letters, digits, spaces"
        " and . _ - /",
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=DEFAULT_CATALOG,
        help="The catalog's assemblies.json",
    )
    parser.add_argument(
        "--downloads",
        type=Path,
        help="A folder to keep NCBI's files in, in a folder per assembly, and to"
        " reuse them from on the next build. A kept file isn't checked again, so"
        " if NCBI replaces a file under the same name, the folder holds the older"
        " one; empty the folder to download afresh",
    )
    args = parser.parse_args(argv)
    counts = build_gene_snapshot(
        read_sources(args.sources), args.out, args.catalog, args.downloads
    )
    print("In all:")
    for table, count in counts.items():
        print(f"{table}: {count:,}")


if __name__ == "__main__":
    main()
