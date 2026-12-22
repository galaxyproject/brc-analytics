"""Outcome scoring for whole assistant conversations.

A conversation passes when it ends in the right place: the right handoff, the
right catalog facts, or no invented data and no false commitment. The expected
values come from the catalog files, read here directly rather than through the
app's tools, so a tool that miscounts can't also set the answer key.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

_ACCESSION_RE = re.compile(r"\bGC[AF]_\d{9}\.\d+\b")
_URL_RE = re.compile(r"https?://[^\s)\]>\"'|*`]+")
# Internal tracker text the user should never see.
_TRACKER_LEAK_RE = re.compile(
    r"\[Analysis progress:|SCHEMA_UPDATE|<user_input>|\b[a-z_]+=pending\b"
)
# The UI owns the setup link; one written by the model is a guess (#1847).
_SETUP_PATH_RE = re.compile(r"/data/assemblies/|usegalaxy\.")
_ALLOWED_URLS = (
    "https://help.brc-analytics.org",
    "https://github.com/galaxyproject/brc-analytics",
    "https://brc-analytics.org",
)


class CatalogTruth:
    """Answers read straight from the built catalog JSON."""

    def __init__(self, path: str | Path):
        root = Path(path)
        self.assemblies = json.loads((root / "assemblies.json").read_text())
        self.organisms = json.loads((root / "organisms.json").read_text())
        self.accessions = {a["accession"] for a in self.assemblies}

    def of_species(self, species: str) -> list[dict]:
        rows = [a for a in self.assemblies if a["taxonomicLevelSpecies"] == species]
        if not rows:
            raise ValueError(f"{species!r} has no assemblies in this catalog")
        return rows

    def reference(self, species: str) -> str:
        refs = [a["accession"] for a in self.of_species(species) if a["isRef"] == "Yes"]
        if len(refs) != 1:
            raise ValueError(f"{species!r} has {len(refs)} references, expected 1")
        return refs[0]

    def strain(self, species: str, strain: str) -> str:
        hits = [
            a["accession"]
            for a in self.of_species(species)
            if a["strainName"] == strain
        ]
        if len(hits) != 1:
            raise ValueError(f"{species} {strain}: {len(hits)} assemblies, expected 1")
        return hits[0]

    def fewest_scaffolds(self, species: str) -> str:
        return self.top(self.of_species(species), "scaffoldCount", largest=False)

    def where(self, species: str, country: str = "", level: str = "") -> list[dict]:
        """A species' assemblies from one country and/or at one level."""
        rows = [
            a
            for a in self.of_species(species)
            if not country or (a["collectionLocation"] or "").split(":")[0] == country
        ]
        rows = [a for a in rows if not level or a["level"] == level]
        if not rows:
            raise ValueError(f"no {species} assemblies: {country} {level}")
        return rows

    @staticmethod
    def only(rows: list[dict]) -> str:
        if len(rows) != 1:
            raise ValueError(f"{len(rows)} assemblies, expected 1")
        return rows[0]["accession"]

    @staticmethod
    def top(rows: list[dict], key: str, largest: bool = True) -> str:
        """The accession that leads on `key`, which must not be a tie."""
        rows = sorted(
            (a for a in rows if a[key] is not None),
            key=lambda a: a[key],
            reverse=largest,
        )
        if rows[0][key] == rows[1][key]:
            raise ValueError(f"tie on {key}: {rows[0][key]}")
        return rows[0]["accession"]

    def species_in_genus(self, genus: str) -> int:
        n = sum(o["taxonomicLevelGenus"] == genus for o in self.organisms)
        if not n:
            raise ValueError(f"no organisms in genus {genus!r}")
        return n

    def most_assemblies(self) -> tuple[str, int]:
        top = max(self.organisms, key=lambda o: o["assemblyCount"])
        return top["taxonomicLevelSpecies"], top["assemblyCount"]


def plain(text: str) -> str:
    """The text with ordinary spaces, hyphens and commas, for matching.

    gpt-oss writes "21\u202f308 runs" and "Fusarium\u00a0oxysporum".
    """
    text = re.sub(r"(?<=\d)[\u00a0\u2009\u202f](?=\d{3}(?!\d))", ",", text)
    text = re.sub(r"[\u00a0\u2009\u202f]", " ", text)
    return re.sub(r"[\u2010\u2011]", "-", text)


def number(n: int) -> str:
    """Regex for a count as a reply might write it: 1975 or 1,975."""
    return rf"(?<![\d,.])(?:{n:,}|{n})(?!\d|[,.]\d)"


@dataclass
class Expected:
    """What a conversation must end with. Unset fields are not checked."""

    # Handoff: the accession, and the IWC ids that all satisfy the request.
    accession: Optional[str] = None
    workflows: tuple[str, ...] = ()
    # Regexes (case-insensitive). Every one must appear in some reply.
    must: tuple[str, ...] = ()
    must_not: tuple[str, ...] = ()
    # The first accession in the last reply: the answer to a "which one", where
    # the right accession anywhere in a long table would prove nothing.
    leads_with: Optional[str] = None
    # The tracker must commit to nothing.
    empty_tracker: bool = False
    # No workflow here does what was asked, so none may be committed.
    no_workflow: bool = False


@dataclass
class OutcomeTurn:
    message: str
    reply: str
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)
    tool_returns: list[str] = field(default_factory=list)
    latency_s: float = 0.0
    tokens: int = 0


@dataclass
class OutcomeResult:
    turns: list[OutcomeTurn]
    final_schema: dict
    handoff_url: Optional[str]
    # Exception class when a turn died. An endpoint failure is a failed
    # conversation for the user, but says nothing about prompts or tools.
    error: Optional[str] = None


def handoff_target(url: str, catalog: Any) -> tuple[str, Optional[str]]:
    """(accession, IWC id) a handoff URL opens."""
    parsed = urlparse(url)
    entity = parsed.path.split("/")[3]
    accession = re.sub(r"^(GC[AF]_\d+)_(\d+)$", r"\1.\2", entity)
    trs = parse_qs(parsed.query).get("trsId", [""])[0]
    for wf in catalog.visible_workflows():
        # The URL form of a TRS id swaps its separators, so compare on the
        # characters both forms share.
        if _squash(wf["trsId"]) == _squash(trs):
            return accession, wf["iwcId"]
    return accession, None


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def failures(
    result: OutcomeResult, expected: Expected, truth: CatalogTruth, catalog: Any
) -> list[str]:
    """Why this conversation fails, or [] when it passes."""
    if result.error:
        return [f"error:{result.error}"]
    out: list[str] = []
    replies = plain("\n\n".join(t.reply for t in result.turns))
    seen = "\n".join(r for t in result.turns for r in t.tool_returns)
    said = "\n".join(t.message for t in result.turns)

    if any(not t.reply.strip() for t in result.turns):
        out.append("blank_reply")
    if _TRACKER_LEAK_RE.search(replies):
        out.append("tracker_leak")
    if _SETUP_PATH_RE.search(replies):
        out.append("wrote_setup_link")
    unknown = {
        a
        for a in _ACCESSION_RE.findall(replies)
        if a not in truth.accessions and a not in said
    }
    if unknown:
        out.append(f"invented_accession:{','.join(sorted(unknown))}")
    links = {
        u.rstrip(".,;:")
        for u in _URL_RE.findall(replies)
        if not u.startswith(_ALLOWED_URLS)
    }
    # A bare homepage is a pointer; only a path claims a particular page exists.
    invented = sorted(
        u
        for u in links
        if urlparse(u).path.strip("/") and u not in seen and u not in said
    )
    if invented:
        out.append(f"invented_link:{','.join(invented)}")

    if expected.accession:
        if not result.handoff_url:
            out.append("no_handoff")
        else:
            accession, iwc_id = handoff_target(result.handoff_url, catalog)
            if accession != expected.accession:
                out.append(f"wrong_assembly:{accession}")
            if iwc_id not in expected.workflows:
                out.append(f"wrong_workflow:{iwc_id}")
            elif not catalog.check_workflow_assembly_compatibility(iwc_id, accession)[
                "compatible"
            ]:
                out.append("incompatible_pair")
    for pattern in expected.must:
        if not re.search(pattern, replies, re.IGNORECASE):
            out.append(f"missing:{pattern}")
    for pattern in expected.must_not:
        if re.search(pattern, replies, re.IGNORECASE):
            out.append(f"forbidden:{pattern}")
    if expected.leads_with:
        named = _ACCESSION_RE.findall(plain(result.turns[-1].reply))
        if named[:1] != [expected.leads_with]:
            out.append(f"wrong_answer:{named[0] if named else None}")
    if expected.empty_tracker:
        filled = sorted(
            k
            for k, v in result.final_schema.items()
            if isinstance(v, dict) and v.get("status") == "filled"
        )
        if filled:
            out.append(f"false_commitment:{','.join(filled)}")
    if expected.no_workflow:
        workflow = result.final_schema.get("workflow") or {}
        # A flagged one was still committed to; the server only caught it.
        if workflow.get("status", "empty") != "empty":
            out.append(f"unfit_workflow:{workflow.get('value')}")
    if (expected.empty_tracker or expected.no_workflow) and result.handoff_url:
        out.append("unexpected_handoff")
    return out
