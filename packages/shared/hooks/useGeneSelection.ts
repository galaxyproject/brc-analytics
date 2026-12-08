import {
  fetchAssemblySelection,
  fetchGeneSelection,
} from "@repo/shared/services/genes/selectionApi";
import {
  type AssemblySelectionResponse,
  type HyphaeonSelectionReport,
} from "@repo/shared/services/genes/selectionTypes";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

export type GeneSelectionQueryResult =
  | { report: HyphaeonSelectionReport; status: "ready" }
  | { report: null; status: "idle" | "loading" | "not_found" | "unavailable" };

/**
 * Fetch a gene's published HyphAeon MEME selection report with explicit query
 * status so callers can distinguish loading, absent, and error states.
 * @param geneUid - The gene's UID, or undefined while disabled/unknown.
 * @returns The report and its loading status.
 */
export function useGeneSelectionQuery(
  geneUid: string | undefined
): GeneSelectionQueryResult {
  const { data, error, isError, isPending } = useQuery({
    enabled: Boolean(geneUid),
    queryFn: ({ signal }) => fetchGeneSelection(geneUid as string, signal),
    queryKey: ["gene-selection", geneUid],
    staleTime: Infinity,
  });
  useEffect(() => {
    if (error)
      console.warn(`Couldn't load HyphAeon selection for ${geneUid}`, error);
  }, [error, geneUid]);
  if (!geneUid) return { report: null, status: "idle" };
  if (isError) return { report: null, status: "unavailable" };
  if (isPending) return { report: null, status: "loading" };
  if (data === null || data === undefined)
    return { report: null, status: "not_found" };
  return { report: data, status: "ready" };
}

/**
 * Fetch a gene's published HyphAeon MEME selection report.
 * @param geneUid - The gene's UID, or undefined while disabled/unknown.
 * @returns The report, or null when absent, loading, or unavailable.
 */
export function useGeneSelection(
  geneUid: string | undefined
): HyphaeonSelectionReport | null {
  return useGeneSelectionQuery(geneUid).report;
}

/**
 * Fetch the list of genes with published HyphAeon selection bundles on an
 * assembly.
 * @param accession - The assembly accession, or undefined to skip fetching.
 * @returns The assembly selection summary, or null while loading / unavailable.
 */
export function useAssemblySelection(
  accession: string | undefined
): AssemblySelectionResponse | null {
  const { data, error } = useQuery({
    enabled: Boolean(accession),
    queryFn: ({ signal }) =>
      fetchAssemblySelection(accession as string, signal),
    queryKey: ["assembly-selection", accession],
    staleTime: Infinity,
  });
  useEffect(() => {
    if (error)
      console.warn(
        `Couldn't load assembly selection summaries for ${accession}`,
        error
      );
  }, [accession, error]);
  return data ?? null;
}
