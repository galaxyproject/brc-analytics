import { API_BASE_URL } from "@repo/shared/config/api";
import {
  type AlignmentSequence,
  type GeneVariation,
} from "@repo/shared/services/genes/types";
import { type StrainDifferences } from "./types";

/**
 * Where each strain other than the reference differs from it, the strains
 * listed apart last.
 * @param variation - The gene's variation.
 * @returns Each strain's differences.
 */
export function getStrainDifferences(
  variation: GeneVariation
): StrainDifferences[] {
  const referenceIndex = variation.strains.indexOf(variation.reference);
  const positions = [...variation.between, ...variation.separateOnly].sort(
    (a, b) => a.position - b.position
  );
  const strains = variation.strains.flatMap((strain, index) =>
    index === referenceIndex
      ? []
      : [
          {
            positions: positions
              .filter((p) => p.differs[index])
              .map((p) => p.position),
            separate: variation.separateStrains.includes(strain),
            strain,
          },
        ]
  );
  return [
    ...strains.filter((s) => !s.separate),
    ...strains.filter((s) => s.separate),
  ];
}

/**
 * The strains named in a sentence, as "A", "A and B" or "A, B and C".
 * @param strains - The strains.
 * @returns The sentence's words.
 */
export function joinStrains(strains: string[]): string {
  if (strains.length < 3) return strains.join(" and ");
  return `${strains.slice(0, -1).join(", ")} and ${strains[strains.length - 1]}`;
}

/**
 * The address of a gene's aligned FASTA file, which downloads as published.
 * @param geneUid - The gene's UID.
 * @param sequence - The protein file, or the DNA aligned by codon.
 * @returns The URL.
 */
export function getGeneAlignmentUrl(
  geneUid: string,
  sequence: AlignmentSequence
): string {
  return `${API_BASE_URL}/genes/${encodeURIComponent(geneUid)}/variation/alignment?sequence=${sequence}`;
}

/**
 * A count of positions, as "1 position" or "3 positions".
 * @param count - The count.
 * @param before - Words between the count and "position", e.g. "more".
 * @returns The words.
 */
export function countPositions(count: number, before = ""): string {
  const noun = count === 1 ? "position" : "positions";
  return [count, before, noun].filter(Boolean).join(" ");
}

/**
 * The caption of the table of positions where the strains differ.
 * @param count - The number of positions.
 * @param separate - The strains listed apart, in words; "" if none.
 * @returns The caption.
 */
export function getBetweenCaption(count: number, separate: string): string {
  const caption = `${countPositions(count)} where the strains differ`;
  return separate ? `${caption}, apart from ${separate}` : caption;
}

/**
 * The words for where only the strains listed apart differ.
 * @param variation - The gene's variation.
 * @returns The summary of the closed table, and the table's caption.
 */
export function getSeparateText(variation: GeneVariation): {
  caption: string;
  summary: string;
} {
  const separate = joinStrains(variation.separateStrains);
  const verb = variation.separateStrains.length === 1 ? "differs" : "differ";
  const count = variation.separateOnly.length;
  return {
    caption: `${countPositions(count, "more")} where only ${separate} ${verb}`,
    summary: `${separate} ${verb} at ${countPositions(count, "more")}, where the other strains match ${variation.reference}`,
  };
}
