"""Read-only access to the gene snapshot, the DuckDB file the gene API reads.

The file is written by catalog_build.genes.build_gene_snapshot. On the servers
it is the snapshot the release's pin names, downloaded at startup (see
app/services/gene_snapshot.py); on a developer's machine it is a local file
named by GENE_SNAPSHOT_PATH. Each snapshot holds one annotation set version
per assembly for now, so every row is the latest.
"""

import atexit
import logging
import shutil
import string
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import timezone
from functools import lru_cache, partial
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Literal,
    Mapping,
    NamedTuple,
    Optional,
    Tuple,
)
from uuid import UUID

import duckdb

from app.models.genes import Gene, GeneSearchResult, GeneSnapshotInfo
from app.services.gene_snapshot import (
    DownloadStopped,
    SnapshotRejected,
    fetch_pinned_snapshot,
)

logger = logging.getLogger(__name__)

# The snapshot schema this service reads (build_gene_snapshot's
# SCHEMA_VERSION); a file of another version is reported unavailable.
SCHEMA_VERSION = 6

# The order aliases are listed in on a gene.
_ALIAS_TYPE_ORDER = (
    "symbol",
    "ncbi_gene_id",
    "transcript_id",
    "protein_accession",
    "old_locus_tag",
)

# Alias types that are a gene's former IDs rather than its current ones.
_FORMER_ALIAS_TYPES_SQL = "'old_locus_tag'"

# Alias types left out of a gene's aliases: they are fields of the gene itself.
_OWN_ALIAS_TYPES_SQL = "'locus_tag', 'name'"

# A snapshot is read-only data from outside the app: it can't reach any file
# but its own, the network or an extension, and its settings can't be
# changed once open.
_DUCKDB_CONFIG = {
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "memory_limit": "1GB",
    "lock_configuration": True,
}


@lru_cache(maxsize=1)
def _duckdb_temp_dir() -> str:
    """An empty temp directory for snapshot connections, one per process.

    DuckDB lets a connection without external access use everything under its
    temp directory, so it gets its own rather than the system's. One per
    process, not per connection: DuckDB refuses a second connection to a file
    open with a different configuration. Removed when the process exits.
    """
    path = tempfile.mkdtemp(prefix="gene-snapshot-")
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


GeneDataStatus = Literal["loading", "ready", "unavailable"]
GeneDataSource = Literal["local", "pinned"]

# Finds the snapshot file to open: its path, and the build it must be (None
# for a local file). Stops early when the event is set.
FindSnapshot = Callable[[threading.Event], Tuple[Path, Optional[str]]]

_LOCAL_HINT = (
    "Build one with catalog_build.genes.build_gene_snapshot (see "
    "catalog/docs/gene-catalog/gene-snapshot-release-design.md)."
)

# Each query returns rows shaped like the response models: column names are
# the models' fields and structs are their nested models.
_LOCATION = 'struct_pack(seq_name, start, "end", strand) AS location'

_GENE_SQL = """
SELECT g.locus_tag, g.name, g.symbol, g.biotype, g.frameshift_note,
       g.assembly_accession,
       a.ucsc_browser_url,
       struct_pack(
           name := a.organism_name,
           species_taxonomy_id := a.species_taxonomy_id,
           taxonomy_id := a.taxonomy_id
       ) AS organism,
       struct_pack(g.seq_name, g.start, g."end", g.strand) AS location,
       g.latest, c.bases AS coding_dna_bases,
       struct_pack(
           annotation_set_version_id := v.asv_id, v.publisher, v.provider,
           v.release_label, v.release_date, v.genes_as_of, f.retrieved_at
       ) AS provenance
FROM gene g
JOIN assembly a ON a.accession = g.assembly_accession
JOIN annotation_set_version v ON v.asv_id = g.asv_id
JOIN annotation_file_version f ON f.sha256 = v.publisher_file_sha256
LEFT JOIN coding_dna c ON c.gene_uid = g.gene_uid AND c.asv_id = g.asv_id
WHERE g.gene_uid = ? AND g.present
ORDER BY v.version DESC
LIMIT 1
"""

_TRANSCRIPTS_SQL = f"""
SELECT gff3_row_id, transcript_id, transcript_product, protein_accession,
       protein_product, {_LOCATION}
FROM transcript
WHERE gene_uid = ? AND asv_id = ?
ORDER BY start, transcript_id, gff3_row_id
"""

_CODING_SEQUENCES_SQL = """
SELECT gff3_row_id, protein_accession, protein_product
FROM coding_sequence
WHERE gene_uid = ? AND asv_id = ?
ORDER BY protein_accession NULLS LAST, gff3_row_id
"""

_PROTEIN_PIECES_SQL = f"""
SELECT cut_from_row_id, gff3_row_id, protein_accession, product, note, {_LOCATION}
FROM protein_piece
WHERE gene_uid = ? AND asv_id = ?
ORDER BY start, "end", gff3_row_id
"""

# From the annotation set version _GENE_SQL reads the gene from.
_CODING_DNA_SQL = """
SELECT coalesce(g.locus_tag, g.name) AS label, c.bases, c.dna
FROM gene g
JOIN annotation_set_version v ON v.asv_id = g.asv_id
LEFT JOIN coding_dna c ON c.gene_uid = g.gene_uid AND c.asv_id = g.asv_id
WHERE g.gene_uid = ? AND g.present
ORDER BY v.version DESC
LIMIT 1
"""

_ALIASES_SQL = f"""
SELECT value, type, type NOT IN ({_FORMER_ALIAS_TYPES_SQL}) AS current,
       publisher, via
FROM alt_id
WHERE gene_uid = ? AND asv_id = ? AND type NOT IN ({_OWN_ALIAS_TYPES_SQL})
ORDER BY list_position({list(_ALIAS_TYPE_ORDER)}, type) NULLS LAST, type, value
"""


# The search's result order; gene_uid last, so it is total.
_SEARCH_ORDER = """tier, term_length, turn, is_ref DESC, assembly_accession,
         coalesce(locus_tag, name), gene_uid"""


def _search_sql(word_count: int, by_assemblies: bool) -> str:
    """The search for a query of word_count words (see _search_params).

    The last word may start a term of the gene: a range of the term-sorted
    table, [word, _next_prefix(word)). Every other word must be a whole term
    of it. The gene's best match on the last word is the one shown.

    Ranked best first: exact locus tag or name, exact other alias, locus tag
    or name prefix, other alias prefix, product word (the build's type_rank
    puts product words after these); then a shorter matched term. Equal
    matches take turns between assemblies, reference assemblies first, and
    within an assembly go by locus tag (else name). Each row also carries the
    number of genes and of assemblies matched before the limit, and the
    gene's latest protein names, most common first, then alphabetically.
    """
    assemblies = (
        " AND assembly_accession IN (SELECT unnest(?::VARCHAR[]))"
        if by_assemblies
        else ""
    )
    # One condition per word before the last, each with its own placeholder,
    # bound in turn to that word. Not one condition over a list of the words:
    # each `term = ?` is a range DuckDB reads by skipping row groups, which a
    # list match isn't.
    whole_words = "".join(
        " AND gene_uid IN (SELECT gene_uid FROM search_term WHERE term = ?)"
        for _ in range(word_count - 1)
    )
    return f"""
WITH best AS (
    SELECT gene_uid, type, term, display,
           type_rank + CASE WHEN term = ? THEN 0 ELSE 2 END AS tier
    FROM search_term
    WHERE term >= ? AND term < ?{assemblies}{whole_words}
    QUALIFY row_number() OVER (
        PARTITION BY gene_uid ORDER BY tier, length(term), type, display
    ) = 1
),
matched AS (
    SELECT b.type, b.display, b.tier, length(b.term) AS term_length,
           g.gene_uid, g.locus_tag, g.name, g.symbol, g.assembly_accession,
           a.organism_name, a.species_taxonomy_id, a.taxonomy_id, a.is_ref,
           row_number() OVER (
               PARTITION BY b.tier, length(b.term), g.assembly_accession
               ORDER BY coalesce(g.locus_tag, g.name), g.gene_uid
           ) AS turn
    FROM best b
    JOIN gene g ON g.gene_uid = b.gene_uid AND g.latest
    JOIN assembly a ON a.accession = g.assembly_accession
),
page AS (
    SELECT *,
           count(*) OVER () AS total,
           count(DISTINCT assembly_accession) OVER () AS assembly_count
    FROM matched
    ORDER BY {_SEARCH_ORDER}
    LIMIT ?
),
protein AS (
    SELECT gene_uid, protein_product
    FROM (
        SELECT gene_uid, protein_product, latest FROM transcript
        UNION ALL
        SELECT gene_uid, protein_product, latest FROM coding_sequence
    )
    WHERE latest AND protein_product IS NOT NULL
      AND gene_uid IN (SELECT gene_uid FROM page)
),
protein_names AS (
    SELECT gene_uid,
           list(protein_product ORDER BY n DESC, protein_product) AS names
    FROM (
        SELECT gene_uid, protein_product, count(*) AS n
        FROM protein
        GROUP BY gene_uid, protein_product
    )
    GROUP BY gene_uid
)
SELECT struct_pack(type, value := display) AS matched_on,
       gene_uid, locus_tag, name, symbol, assembly_accession,
       struct_pack(
           name := organism_name,
           species_taxonomy_id := species_taxonomy_id,
           taxonomy_id := taxonomy_id
       ) AS organism,
       coalesce(p.names, []::VARCHAR[]) AS protein_names,
       total, assembly_count
FROM page
LEFT JOIN protein_names p USING (gene_uid)
ORDER BY {_SEARCH_ORDER}
"""


def _search_params(
    words: List[str], assemblies: Optional[List[str]], limit: int
) -> List[Any]:
    """_search_sql's parameters, for lowercased words."""
    *others, last = words
    by_assemblies = [assemblies] if assemblies is not None else []
    return [last, last, _next_prefix(last), *by_assemblies, *others, limit]


# The number of latest genes in each assembly of the snapshot.
_COVERAGE_SQL = """
SELECT a.accession, count(g.gene_uid) AS genes
FROM assembly a
LEFT JOIN gene g ON g.assembly_accession = a.accession AND g.latest
GROUP BY a.accession
ORDER BY a.accession
"""


class GeneSearchPage(NamedTuple):
    results: List[GeneSearchResult]
    # Whether more genes matched than were returned.
    truncated: bool
    # Every gene matched, and the assemblies they are in, not just this page.
    total: int
    assembly_count: int


# The surrogate code points, U+D800 to U+DFFF: not characters, so no string
# DuckDB takes holds one.
_SURROGATES = range(0xD800, 0xE000)


def _next_prefix(word: str) -> Optional[str]:
    """The least string after every string that starts with word, or None
    when there is none: a word of only the last code point, U+10FFFF. No
    term starts with one, and None makes the range empty."""
    stem = word.rstrip(chr(sys.maxunicode))
    if not stem:
        return None
    following = ord(stem[-1]) + 1
    if following in _SURROGATES:
        following = _SURROGATES.stop
    return stem[:-1] + chr(following)


def _records(cur: duckdb.DuckDBPyConnection) -> List[Dict[str, Any]]:
    columns = [d[0] for d in cur.description]
    return [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]


class GeneCatalogService:
    """Read-only access to one gene snapshot file.

    Made with local(), which opens its file at once, or pinned(), which
    starts "loading" and downloads its snapshot in the background once
    start() is called. Gene requests are answered only when it is "ready".
    """

    def __init__(
        self, frontend_url: str, source: GeneDataSource, find_snapshot: FindSnapshot
    ):
        self.frontend_url = frontend_url.rstrip("/")
        self.source = source
        self.status: GeneDataStatus = "loading"
        self.snapshot: Optional[GeneSnapshotInfo] = None
        # The words the snapshot's product words leave out, and their least
        # length; read from the snapshot (see search_words).
        self._stop_words: frozenset[str] = frozenset()
        self._min_word_length = 0
        # Read once at open; the snapshot doesn't change while open.
        self._genes_by_assembly: Mapping[str, int] = {}
        self._con: Optional[duckdb.DuckDBPyConnection] = None
        # Held only while a request's cursor is made from the shared
        # connection, as SRAMirrorService does; the queries run unlocked.
        self._cursor_lock = threading.Lock()
        self._find_snapshot = find_snapshot
        self._loader: Optional[threading.Thread] = None
        self._stop = threading.Event()
        # Held while the loader publishes its connection and while close()
        # takes it down, so a loader finishing at shutdown can't leave one open.
        self._open_lock = threading.Lock()

    @classmethod
    def local(cls, path: str, frontend_url: str) -> "GeneCatalogService":
        """Serve a file on this machine, for local development."""
        service = cls(frontend_url, "local", lambda _stop: (Path(path), None))
        service._load()
        return service

    @classmethod
    def pinned(
        cls, pin_path: Path, download_dir: Path, frontend_url: str
    ) -> "GeneCatalogService":
        """Serve the snapshot the release's pin names, once start() fetches it."""
        find = partial(
            fetch_pinned_snapshot,
            pin_path,
            download_dir,
            schema_version=SCHEMA_VERSION,
        )
        return cls(frontend_url, "pinned", find)

    def start(self) -> None:
        """Load the snapshot in the background, unless it already is loaded."""
        if self.status != "loading" or self._loader is not None:
            return
        self._loader = threading.Thread(
            target=self._load, name="gene-snapshot", daemon=True
        )
        self._loader.start()

    def _load(self) -> None:
        try:
            path, pinned_build_id = self._find_snapshot(self._stop)
            self._open(path, pinned_build_id)
        except DownloadStopped:
            return
        except Exception as exc:
            # Only the gene features go: the rest of the app keeps serving.
            self.status = "unavailable"
            hint = f" {_LOCAL_HINT}" if self.source == "local" else ""
            logger.error("Gene data is unavailable: %s.%s", exc, hint)

    def _open(self, path: Path, pinned_build_id: Optional[str] = None) -> None:
        """Open the snapshot at path and check it is one this service reads.

        A pinned snapshot must also be the build its pin names: the checksum
        proves the file is the one published, and this that the pin, which
        could be edited by hand, describes it.
        """
        if not path.is_file():
            raise FileNotFoundError(f"no file at {path}")
        con = duckdb.connect(
            str(path),
            read_only=True,
            config={**_DUCKDB_CONFIG, "temp_directory": _duckdb_temp_dir()},
        )
        try:
            row = con.execute(
                'SELECT build_id, "update", schema_version, search_stop_words,'
                " search_min_word_length FROM snapshot"
            ).fetchone()
            if row is None:
                raise duckdb.InvalidInputException("its snapshot table is empty")
            build_id, update, schema_version, stop_words, min_word_length = row
            if schema_version != SCHEMA_VERSION:
                raise duckdb.InvalidInputException(
                    f"its schema version is {schema_version}, not {SCHEMA_VERSION}"
                )
            if pinned_build_id is not None and build_id != pinned_build_id:
                raise SnapshotRejected(
                    f"it is build {build_id}, not the pinned {pinned_build_id}"
                )
            # Run each query once, so a missing table or column fails here
            # rather than on every request.
            nil = UUID(int=0)
            for sql, params in (
                (_GENE_SQL, [nil]),
                (_TRANSCRIPTS_SQL, [nil, ""]),
                (_CODING_SEQUENCES_SQL, [nil, ""]),
                (_PROTEIN_PIECES_SQL, [nil, ""]),
                (_CODING_DNA_SQL, [nil]),
                (_ALIASES_SQL, [nil, ""]),
                (_search_sql(2, True), _search_params(["a", "b"], [""], 1)),
            ):
                con.execute(sql, params).fetchall()
            genes_by_assembly = dict(con.execute(_COVERAGE_SQL).fetchall())
            snapshot = GeneSnapshotInfo(build_id=build_id, update=update)
        except BaseException:
            con.close()
            raise
        with self._open_lock:
            if self._stop.is_set():
                con.close()
                raise DownloadStopped
            self._con = con
            self._stop_words = frozenset(stop_words)
            self._min_word_length = min_word_length
            self._genes_by_assembly = genes_by_assembly
            self.snapshot = snapshot
            self.status = "ready"
        logger.info("Gene snapshot loaded (%s): build %s", self.source, build_id)

    def health(self) -> Dict[str, Optional[str]]:
        """The short status the health check reports; reasons go to the log."""
        return {
            "status": self.status,
            "source": self.source,
            "build_id": self.snapshot.build_id if self.snapshot else None,
        }

    def is_available(self) -> bool:
        return self.snapshot is not None

    def page_url(self, gene_uid: UUID) -> str:
        # The site serves gene pages at /data/genes/detail?uid= until
        # /data/genes/<gene_uid> is routed.
        return f"{self.frontend_url}/data/genes/detail?uid={gene_uid}"

    @contextmanager
    def _cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """A cursor for one request.

        One per request: FastAPI runs sync routes on a thread pool, and a
        DuckDB connection isn't safe to share across threads. A cursor is an
        independent connection onto the open database.
        """
        if self._con is None:
            raise RuntimeError("Gene snapshot is unavailable")
        with self._cursor_lock:
            cur = self._con.cursor()
        try:
            yield cur
        finally:
            cur.close()

    def get_gene(self, gene_uid: UUID) -> Optional[Gene]:
        """The gene with this UID, or None if the snapshot doesn't have it."""
        with self._cursor() as cur:
            genes = _records(cur.execute(_GENE_SQL, [gene_uid]))
            if not genes:
                return None
            # Its other rows from the same annotation set version as the gene
            # row, which isn't the latest if the gene was dropped.
            asv_id = genes[0]["provenance"]["annotation_set_version_id"]
            transcripts = _records(cur.execute(_TRANSCRIPTS_SQL, [gene_uid, asv_id]))
            coding_sequences = _records(
                cur.execute(_CODING_SEQUENCES_SQL, [gene_uid, asv_id])
            )
            aliases = _records(cur.execute(_ALIASES_SQL, [gene_uid, asv_id]))
            pieces = _records(cur.execute(_PROTEIN_PIECES_SQL, [gene_uid, asv_id]))

        # Each piece goes to the transcript or coding sequence it is cut from.
        cut_from: Dict[str, List[Dict[str, Any]]] = {}
        for piece in pieces:
            cut_from.setdefault(piece.pop("cut_from_row_id"), []).append(piece)
        for owner in [*transcripts, *coding_sequences]:
            owner["protein_pieces"] = cut_from.get(owner["gff3_row_id"], [])

        gene = genes[0]
        # Stored as UTC without a zone.
        provenance = gene["provenance"]
        provenance["retrieved_at"] = provenance["retrieved_at"].replace(
            tzinfo=timezone.utc
        )
        return Gene.model_validate(
            {
                **gene,
                "gene_uid": gene_uid,
                "transcripts": transcripts,
                "coding_sequences": coding_sequences,
                "aliases": aliases,
                # The row read is the gene's last present one; it is the latest
                # unless a newer annotation set version dropped the gene.
                "status": "current" if gene["latest"] else "not_in_latest",
                "page_url": self.page_url(gene_uid),
            }
        )

    def get_coding_dna(self, gene_uid: UUID) -> Optional[str]:
        """The gene's longest coding sequence, whole, as one FASTA record named
        after the gene; None if the snapshot has none for it."""
        with self._cursor() as cur:
            row = cur.execute(_CODING_DNA_SQL, [gene_uid]).fetchone()
        if row is None or row[2] is None:
            return None
        label, bases, dna = row
        return f">{label} longest coding sequence, {bases} bases\n{dna}\n"

    def search_words(self, query: str) -> List[str]:
        """The words of a query that search matches, normalized as the
        snapshot's terms are: lowercased and trimmed of surrounding
        punctuation, so "(AMA1)" is ama1.

        With several words, those no product word can be are left out: stop
        words and words shorter than the snapshot's least, so "apical
        membrane antigen 1" searches apical membrane antigen. If that leaves
        none, the last word is kept. A lone word is always kept: it may start
        a longer term, or be a short alias.
        """
        words = [w.strip(string.punctuation) for w in query.lower().split()]
        words = [w for w in words if w]
        kept = [
            w
            for w in words
            if len(w) >= self._min_word_length and w not in self._stop_words
        ]
        return kept or words[-1:]

    def search_genes(
        self, words: List[str], assemblies: Optional[List[str]], limit: int
    ) -> GeneSearchPage:
        """The genes a search's words find, best first, in the given
        assemblies, else in all. The words are lowercase; there is at least
        one."""
        sql = _search_sql(len(words), assemblies is not None)
        params = _search_params(words, assemblies, limit)
        with self._cursor() as cur:
            rows = _records(cur.execute(sql, params))
        total = rows[0]["total"] if rows else 0
        assembly_count = rows[0]["assembly_count"] if rows else 0
        results = [
            GeneSearchResult.model_validate(
                {**row, "page_url": self.page_url(row["gene_uid"])}
            )
            for row in rows
        ]
        return GeneSearchPage(results, total > limit, total, assembly_count)

    def genes_by_assembly(self) -> Mapping[str, int]:
        """The number of genes in each of the snapshot's assemblies."""
        return self._genes_by_assembly

    def close(self) -> None:
        with self._open_lock:
            self._stop.set()
            if self._con is not None:
                self._con.close()
                self._con = None
