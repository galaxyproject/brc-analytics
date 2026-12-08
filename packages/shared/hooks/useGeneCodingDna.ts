import { fetchGene, fetchGeneCodingDna } from "@repo/shared/services/genes/api";
import {
  type Gene,
  type GeneCodingDna,
} from "@repo/shared/services/genes/types";
import { useQuery } from "@tanstack/react-query";

export type GeneCodingDnaState =
  | { codingDna: GeneCodingDna; gene: Gene; status: "found" }
  | { status: "loading" }
  | { status: "unavailable" };

/**
 * Fetch a gene and its coding DNA.
 * @param geneUid - The gene's UID.
 * @returns Both, loading, or unavailable: when the gene doesn't exist or has no
 * coding DNA, or the API can't be reached.
 */
export function useGeneCodingDna(geneUid: string): GeneCodingDnaState {
  const { data, isPending } = useQuery({
    queryFn: async ({ signal }) => {
      const [result, codingDna] = await Promise.all([
        fetchGene(geneUid, signal),
        fetchGeneCodingDna(geneUid, signal),
      ]);
      return result.status === "found" && codingDna
        ? { codingDna, gene: result.gene }
        : null;
    },
    queryKey: ["gene-coding-dna", geneUid],
    // Answered once: "unavailable" doesn't turn into "found" when the reader
    // comes back to the tab, and replace a form they have started to fill in.
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
    staleTime: Infinity,
  });
  if (isPending) return { status: "loading" };
  return data ? { ...data, status: "found" } : { status: "unavailable" };
}
