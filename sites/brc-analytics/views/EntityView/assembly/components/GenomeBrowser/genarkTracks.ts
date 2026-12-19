import { uri } from "@brc/views/EntityView/assembly/components/jbrowse/utils";
import { buildHubBaseUrl } from "@repo/shared/utils/galaxy-api/url-utils";
import { type JBrowseTrack } from "./components/JBrowseView/types";

export interface TrackDbStanza {
  fields: Record<string, string>;
  track: string;
}

export interface GenArkTracks {
  defaultTrack?: JBrowseTrack;
  tracks: JBrowseTrack[];
}

export const EMPTY_GENARK_TRACKS: GenArkTracks = {
  tracks: [],
};

interface CuratedTrackSpec {
  category: string;
  defaultGene?: boolean;
  disableGeneHeuristic?: boolean;
  key: string;
  kind: "bigbed" | "bigwig";
  name: string;
}

// Ordered both for clean track-selector grouping and for default gene-track
// preference: the first present defaultGene track opens automatically.
const CURATED_TRACKS: readonly CuratedTrackSpec[] = [
  {
    category: "Genes",
    defaultGene: true,
    key: "veupathGenes",
    kind: "bigbed",
    name: "VEuPathDB genes",
  },
  {
    category: "Genes",
    defaultGene: true,
    key: "ncbiRefSeq",
    kind: "bigbed",
    name: "NCBI RefSeq genes",
  },
  {
    category: "Genes",
    defaultGene: true,
    key: "ncbiGene",
    kind: "bigbed",
    name: "NCBI GenBank genes",
  },
  {
    category: "Genes",
    defaultGene: true,
    key: "augustus",
    kind: "bigbed",
    name: "Augustus gene predictions",
  },
  {
    category: "Genes",
    key: "xenoRefGene",
    kind: "bigbed",
    name: "RefSeq mRNAs (other species)",
  },
  {
    category: "Sequence",
    key: "gc5Base",
    kind: "bigwig",
    name: "GC percent (5 bp)",
  },
  {
    category: "Repeats",
    disableGeneHeuristic: true,
    key: "repeatMasker",
    kind: "bigbed",
    name: "RepeatMasker",
  },
  {
    category: "Repeats",
    disableGeneHeuristic: true,
    key: "simpleRepeat",
    kind: "bigbed",
    name: "Simple repeats (TRF)",
  },
  {
    category: "Assembly",
    disableGeneHeuristic: true,
    key: "allGaps",
    kind: "bigbed",
    name: "Assembly gaps",
  },
];

const BIGBED_EXTENSION = /\.(?:bb|bigbed)$/i;
const BIGWIG_EXTENSION = /\.(?:bw|bigwig)$/i;

/**
 * Resolve a stanza's bigDataUrl against the assembly's UCSC hub directory.
 * Rejects URLs that leave the UCSC hub host or lack the expected extension.
 * @param hubBaseUrl - The assembly's UCSC hub base URL, without trailing slash.
 * @param bigDataUrl - Raw bigDataUrl value from trackDb.txt.
 * @param kind - Expected track file format.
 * @returns The resolved URL, or undefined if rejected.
 */
function resolveTrackUrl(
  hubBaseUrl: string,
  bigDataUrl: string,
  kind: CuratedTrackSpec["kind"]
): string | undefined {
  let allowedOrigin: string;
  let resolved: URL;
  try {
    allowedOrigin = new URL(hubBaseUrl).origin;
    resolved = new URL(bigDataUrl, `${hubBaseUrl}/`);
  } catch {
    return undefined;
  }
  if (resolved.origin !== allowedOrigin) return undefined;
  const pattern = kind === "bigwig" ? BIGWIG_EXTENSION : BIGBED_EXTENSION;
  if (!pattern.test(resolved.pathname)) return undefined;
  return resolved.toString();
}

/**
 * Join backslash-continued lines in trackDb.txt into logical lines.
 * @param text - Raw trackDb.txt text.
 * @returns Logical lines after joining trailing-backslash continuations.
 */
function joinContinuationLines(text: string): string[] {
  const rawLines = text.split(/\r?\n/);
  const logicalLines: string[] = [];
  for (let i = 0; i < rawLines.length; i++) {
    let line = rawLines[i];
    while (line.endsWith("\\") && i + 1 < rawLines.length) {
      i += 1;
      line = `${line.slice(0, -1)}${rawLines[i]}`;
    }
    logicalLines.push(line);
  }
  return logicalLines;
}

/**
 * Split a trimmed trackDb directive line into its key and value.
 * @param line - Trimmed non-empty, non-comment trackDb line.
 * @returns Key/value tuple, or undefined if the line has no value.
 */
function splitDirective(line: string): [string, string] | undefined {
  const sep = line.search(/\s/);
  if (sep < 1) return undefined;
  const key = line.slice(0, sep);
  const value = line.slice(sep).trim();
  return value ? [key, value] : undefined;
}

/**
 * Parse a UCSC hub trackDb.txt file into stanzas.
 * Handles indented subtracks, `#` comments, and backslash line continuations.
 * @param text - Raw contents of trackDb.txt.
 * @returns Parsed stanzas that declare a `track` name.
 */
export function parseTrackDb(text: string): TrackDbStanza[] {
  const stanzas: TrackDbStanza[] = [];
  let current: Record<string, string> | null = null;

  const flush = (): void => {
    if (current?.track) stanzas.push({ fields: current, track: current.track });
    current = null;
  };

  for (const rawLine of joinContinuationLines(text)) {
    const line = rawLine.trim();
    if (!line) {
      flush();
      continue;
    }
    if (line.startsWith("#")) continue;
    const directive = splitDirective(line);
    if (!directive) continue;
    const [key, value] = directive;
    if (key === "track" && current?.track) flush();
    if (!current) current = {};
    current[key] = value;
  }
  flush();
  return stanzas;
}

/**
 * Build one JBrowse track config for a resolved GenArk track.
 * @param accession - The assembly's accession.
 * @param spec - Curated track specification.
 * @param url - Resolved track file URL.
 * @returns The JBrowse track config.
 */
function toJBrowseTrack(
  accession: string,
  spec: CuratedTrackSpec,
  url: string
): JBrowseTrack {
  const trackId = `genark-${accession}-${spec.key}`;
  if (spec.kind === "bigwig") {
    return {
      adapter: { bigWigLocation: uri(url), type: "BigWigAdapter" },
      assemblyNames: [accession],
      category: [spec.category],
      name: spec.name,
      trackId,
      type: "QuantitativeTrack",
    };
  }
  return {
    adapter: {
      bigBedLocation: uri(url),
      ...(spec.disableGeneHeuristic ? { disableGeneHeuristic: true } : {}),
      type: "BigBedAdapter",
    },
    assemblyNames: [accession],
    category: [spec.category],
    name: spec.name,
    trackId,
    type: "FeatureTrack",
  };
}

/**
 * Select curated UCSC GenArk tracks from an assembly's trackDb.txt and build
 * JBrowse 2 track configs for them. Picks at most one default-visible gene
 * track; all other available tracks are registered in the track selector.
 * @param accession - The assembly's accession.
 * @param trackDbText - Raw contents of the assembly's trackDb.txt.
 * @returns The curated tracks and the trackIds to open by default.
 */
export function buildGenArkTracks(
  accession: string,
  trackDbText: string
): GenArkTracks {
  return selectCuratedTracks(accession, parseTrackDb(trackDbText));
}

/**
 * Build JBrowse 2 track configs for the curated tracks among parsed stanzas.
 * @param accession - The assembly's accession.
 * @param stanzas - Parsed trackDb.txt stanzas.
 * @returns The curated tracks and the default gene track, if any.
 */
function selectCuratedTracks(
  accession: string,
  stanzas: TrackDbStanza[]
): GenArkTracks {
  const hubBaseUrl = buildHubBaseUrl(accession);
  const byTrack = new Map<string, TrackDbStanza>();
  for (const stanza of stanzas) {
    if (!byTrack.has(stanza.track)) byTrack.set(stanza.track, stanza);
  }

  const tracks: JBrowseTrack[] = [];
  let defaultTrack: JBrowseTrack | undefined;

  for (const spec of CURATED_TRACKS) {
    const rawUrl = byTrack.get(spec.key)?.fields.bigDataUrl;
    if (!rawUrl) continue;
    const url = resolveTrackUrl(hubBaseUrl, rawUrl, spec.kind);
    if (!url) continue;

    const track = toJBrowseTrack(accession, spec, url);
    tracks.push(track);
    if (spec.defaultGene && !defaultTrack) {
      defaultTrack = track;
    }
  }

  return { defaultTrack, tracks };
}

export const TRACK_DB_TIMEOUT_MS = 5000;

/**
 * Fetch and parse the curated UCSC GenArk tracks for an assembly.
 * Aborts after a short timeout so an unreachable UCSC host can't stall the
 * genome browser for published Galaxy tracks, and rejects a trackDb.txt with
 * no tracks at all.
 * @param accession - The assembly's accession.
 * @param signal - Optional abort signal.
 * @param timeoutMs - Timeout in milliseconds before aborting the request.
 * @returns The curated tracks for the assembly.
 * @throws When UCSC errors, times out, or serves a trackDb.txt with no tracks.
 */
export async function fetchGenArkTracks(
  accession: string,
  signal?: AbortSignal,
  timeoutMs: number = TRACK_DB_TIMEOUT_MS
): Promise<GenArkTracks> {
  const url = `${buildHubBaseUrl(accession)}/trackDb.txt`;
  const controller = new AbortController();
  const onAbort = (): void => controller.abort();
  if (signal?.aborted) {
    controller.abort();
  } else {
    signal?.addEventListener("abort", onAbort, { once: true });
  }
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, { signal: controller.signal });
    if (!response.ok) {
      throw new Error(
        `UCSC GenArk trackDb.txt returned ${response.status} for ${accession}`
      );
    }
    const stanzas = parseTrackDb(await response.text());
    // Every BRC assembly should have a hub, so an empty trackDb.txt means
    // something is wrong upstream rather than that there's nothing to show.
    if (stanzas.length === 0) {
      throw new Error(`UCSC GenArk trackDb.txt for ${accession} has no tracks`);
    }
    return selectCuratedTracks(accession, stanzas);
  } finally {
    clearTimeout(timeoutId);
    signal?.removeEventListener("abort", onAbort);
  }
}
