"""Anton's P. vivax gene alignments, and where a gene's protein differs
between strains.

The pin (app/data/genes/alignments-pin.json) names a ZIP of aligned FASTA
files, a protein and a codon file per gene, named by the gene's locus tag in
the pinned assembly. The whole ZIP is checked when it loads, and refused if
any file is malformed. A gene's alignment is used only if its reference
sequence's DNA is the gene's own coding DNA in the gene data.
"""

import hashlib
import logging
import re
import threading
import zipfile
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Literal, Optional, Tuple

from app.models.genes import GeneVariation, VariationPosition
from app.services.gene_catalog import AlignmentKey
from app.services.gene_snapshot import (
    DownloadStopped,
    PinnedFile,
    download_pinned_file,
    read_pin,
)

# Temporary: this module, its pin and the ZIP go when Rico's alignments
# replace Anton's.

logger = logging.getLogger(__name__)

AlignmentKind = Literal["protein", "codon"]

_MEMBER = re.compile(r"(?P<locus_tag>[A-Za-z0-9_]+)\.(?P<kind>protein|codon)\.aln\.fa")
_RESIDUES: Dict[AlignmentKind, re.Pattern] = {
    "protein": re.compile(r"[A-Z*-]+"),
    "codon": re.compile(r"[ACGTURYSWKMBDHVN-]+"),
}
# Not an amino acid a strain can be said to differ by.
_NOT_COMPARED = frozenset("-*X")
_STOP_CODONS = frozenset({"TAA", "TAG", "TGA"})


class GeneAlignmentPin(PinnedFile):
    """The alignments a release serves, and how to read them."""

    assembly_accession: str
    reference: str
    reference_label: str
    separate_strains: Tuple[str, ...]
    source_url: str
    source_sha256: str


class AlignmentsRejected(Exception):
    """The ZIP isn't one this service reads."""


# Sequence names, in file order, and their aligned sequences.
Alignment = Dict[str, str]


def parse_alignment(text: str, kind: AlignmentKind, reference: str) -> Alignment:
    """An aligned FASTA file's sequences, by name, in file order.

    Raises:
        AlignmentsRejected: a name is empty or repeated, a sequence has a
            character this kind of file can't have, the sequences differ in
            length, or the reference isn't there.
    """
    names: List[str] = []
    parts: Dict[str, List[str]] = {}
    for line in text.splitlines():
        if line.startswith(">"):
            name = line[1:].strip()
            if not name or name in parts:
                raise AlignmentsRejected(f"sequence name {name!r} is empty or repeated")
            names.append(name)
            parts[name] = []
        elif line:
            if not names or not _RESIDUES[kind].fullmatch(line):
                raise AlignmentsRejected(f"{line[:20]!r} isn't {kind} alignment")
            parts[names[-1]].append(line)
    alignment = {name: "".join(parts[name]) for name in names}
    if reference not in alignment:
        raise AlignmentsRejected(f"it has no {reference}")
    if len({len(sequence) for sequence in alignment.values()}) != 1:
        raise AlignmentsRejected("its sequences differ in length")
    return alignment


def check_pair(protein: Alignment, codon: Alignment) -> None:
    """Raises AlignmentsRejected unless both files align the same sequences,
    the codon file three bases to each protein column."""
    if list(protein) != list(codon):
        raise AlignmentsRejected("its protein and codon files name other sequences")
    protein_columns = len(next(iter(protein.values())))
    if len(next(iter(codon.values()))) != 3 * protein_columns:
        raise AlignmentsRejected("its codon file isn't three times its protein file")


def _digest(bases: str) -> bytes:
    return hashlib.sha256(bases.encode()).digest()


def dna_digest(aligned: str) -> bytes:
    """A fingerprint of an aligned DNA sequence's bases, without its gaps."""
    return _digest(aligned.replace("-", ""))


def is_coding_dna(digest: bytes, dna: str) -> bool:
    """Whether the bases dna_digest fingerprinted are this coding DNA, whole
    or less its final stop codon."""
    return digest == _digest(dna) or (
        dna[-3:] in _STOP_CODONS and digest == _digest(dna[:-3])
    )


def differing_positions(
    protein: Alignment, reference: str, separate: FrozenSet[str]
) -> Tuple[List[VariationPosition], List[VariationPosition]]:
    """The reference's positions where the strains' amino acids differ.

    Positions are numbered along the reference's own amino acids; columns
    where it has none are skipped. A gap, a stop or an unknown amino acid
    isn't counted. Returns the positions where the strains other than the
    separate ones differ, then those where they differ only with the
    separate ones; each lists every strain's amino acid in file order, and
    whether it differs from the reference's.
    """
    strains = list(protein)
    sequences = [protein[name] for name in strains]
    main = [i for i, name in enumerate(strains) if name not in separate]
    between: List[VariationPosition] = []
    separate_only: List[VariationPosition] = []
    position = 0
    for column, ours in enumerate(protein[reference]):
        if ours == "-":
            continue
        position += 1
        residues = [sequence[column] for sequence in sequences]
        if len({r for r in residues if r not in _NOT_COMPARED}) < 2:
            continue
        found = VariationPosition(
            position=position,
            residues=residues,
            differs=[
                r != ours and r not in _NOT_COMPARED and ours not in _NOT_COMPARED
                for r in residues
            ],
        )
        if len({residues[i] for i in main} - _NOT_COMPARED) > 1:
            between.append(found)
        else:
            separate_only.append(found)
    return between, separate_only


def _member(locus_tag: str, kind: AlignmentKind) -> str:
    return f"{locus_tag}.{kind}.aln.fa"


def _read(
    zf: zipfile.ZipFile, locus_tag: str, kind: AlignmentKind, reference: str
) -> Alignment:
    return parse_alignment(zf.read(_member(locus_tag, kind)).decode(), kind, reference)


def check_zip(zf: zipfile.ZipFile, reference: str) -> Dict[str, bytes]:
    """Each gene's reference DNA fingerprint, by locus tag, once every file
    is checked.

    Raises:
        AlignmentsRejected: a member isn't a gene's protein or codon
            alignment, a gene lacks either, or a file is malformed.
    """
    kinds: Dict[str, set] = {}
    for name in zf.namelist():
        match = _MEMBER.fullmatch(name)
        if match is None:
            raise AlignmentsRejected(f"{name} isn't a gene's alignment")
        kinds.setdefault(match["locus_tag"], set()).add(match["kind"])
    digests: Dict[str, bytes] = {}
    for locus_tag, found in kinds.items():
        if found != {"protein", "codon"}:
            raise AlignmentsRejected(f"{locus_tag} lacks an alignment")
        try:
            protein = _read(zf, locus_tag, "protein", reference)
            codon = _read(zf, locus_tag, "codon", reference)
            check_pair(protein, codon)
        except AlignmentsRejected as exc:
            raise AlignmentsRejected(f"{locus_tag}: {exc}") from exc
        digests[locus_tag] = dna_digest(codon[reference])
    return digests


@dataclass(frozen=True)
class _Loaded:
    # Open for the service's life: ZipFile reads members from several
    # threads safely, and opening it reads the whole directory.
    zip: zipfile.ZipFile
    pin: GeneAlignmentPin
    digests: Dict[str, bytes]


FindAlignments = Callable[[threading.Event], Tuple[Path, GeneAlignmentPin]]


def _fetch(
    pin_path: Path, directory: Path, stop: threading.Event
) -> Tuple[Path, GeneAlignmentPin]:
    pin = read_pin(pin_path, GeneAlignmentPin)
    return download_pinned_file(pin, directory, stop), pin


def _open(path: Path, pin: GeneAlignmentPin) -> _Loaded:
    zf = zipfile.ZipFile(path)
    try:
        return _Loaded(zip=zf, pin=pin, digests=check_zip(zf, pin.reference))
    except BaseException:
        zf.close()
        raise


class GeneAlignmentService:
    """The alignments a release serves, loaded once start() is called.

    Has its own thread and status, apart from the gene data's, so the gene
    data never waits on the alignments or fails with them.
    """

    def __init__(self, find: FindAlignments):
        self._find = find
        self._loaded: Optional[_Loaded] = None
        self._loader: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._open_lock = threading.Lock()

    @classmethod
    def local(cls, path: str, pin_path: Path) -> "GeneAlignmentService":
        """Serve a ZIP on this machine, read as the pin says, for development."""
        return cls(lambda _stop: (Path(path), read_pin(pin_path, GeneAlignmentPin)))

    @classmethod
    def pinned(cls, pin_path: Path, directory: Path) -> "GeneAlignmentService":
        """Serve the ZIP the release's pin names, once start() fetches it."""
        return cls(partial(_fetch, pin_path, directory))

    def start(self) -> None:
        """Load the alignments in the background, unless already started."""
        if self._loader is not None:
            return
        self._loader = threading.Thread(
            target=self._load, name="gene-alignments", daemon=True
        )
        self._loader.start()

    def close(self) -> None:
        with self._open_lock:
            self._stop.set()
            if self._loaded is not None:
                self._loaded.zip.close()

    def _load(self) -> None:
        try:
            loaded = _open(*self._find(self._stop))
        except DownloadStopped:
            return
        except Exception as exc:
            # Only the Variation tab goes: gene pages work without it.
            logger.error("Gene alignments are unavailable: %s", exc)
            return
        # Held while publishing and while close() runs, so a load finishing at
        # shutdown can't leave the ZIP open.
        with self._open_lock:
            if self._stop.is_set():
                loaded.zip.close()
            else:
                self._loaded = loaded

    @property
    def ready(self) -> bool:
        return self._loaded is not None

    def _locus_tag(self, loaded: _Loaded, key: AlignmentKey) -> Optional[str]:
        """The gene's locus tag, if the alignments have its coding DNA."""
        if key.assembly_accession != loaded.pin.assembly_accession:
            return None
        if key.locus_tag is None or key.dna is None:
            return None
        digest = loaded.digests.get(key.locus_tag)
        if digest is None or not is_coding_dna(digest, key.dna):
            return None
        return key.locus_tag

    def variation(self, key: AlignmentKey) -> Optional[GeneVariation]:
        """Where the gene's protein differs between strains; None if there is
        no alignment of its coding DNA. Call only when ready."""
        loaded = self._loaded
        assert loaded is not None, "call only when ready"
        locus_tag = self._locus_tag(loaded, key)
        if locus_tag is None:
            return None
        pin = loaded.pin
        protein = _read(loaded.zip, locus_tag, "protein", pin.reference)
        separate = frozenset(pin.separate_strains)
        between, separate_only = differing_positions(protein, pin.reference, separate)
        return GeneVariation(
            strains=[
                pin.reference_label if name == pin.reference else name
                for name in protein
            ],
            reference=pin.reference_label,
            separate_strains=[name for name in protein if name in separate],
            protein_length=len(protein[pin.reference].replace("-", "")),
            between=between,
            separate_only=separate_only,
            source_url=pin.source_url,
        )

    def alignment_file(
        self, key: AlignmentKey, kind: AlignmentKind
    ) -> Optional[Tuple[str, bytes]]:
        """The gene's alignment file, its name and bytes as written; None as
        for variation(). Call only when ready."""
        loaded = self._loaded
        assert loaded is not None, "call only when ready"
        locus_tag = self._locus_tag(loaded, key)
        if locus_tag is None:
            return None
        name = _member(locus_tag, kind)
        return name, loaded.zip.read(name)
