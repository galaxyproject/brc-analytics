import { apiClient } from "@repo/shared/services/api-client/api-client";
import { HTTPError } from "ky";
import {
  type AssemblySelectionResponse,
  type HyphaeonSelectionReport,
} from "./selectionTypes";

/**
 * Fetch a gene's published HyphAeon MEME selection report.
 * @param geneUid - The gene's UID.
 * @param signal - Aborts the request.
 * @returns The selection report, or null when the gene has none.
 */
export async function fetchGeneSelection(
  geneUid: string,
  signal?: AbortSignal
): Promise<HyphaeonSelectionReport | null> {
  try {
    return await apiClient.getGeneSelection(geneUid, signal);
  } catch (error) {
    if (isNotFound(error)) return null;
    throw error;
  }
}

/**
 * Fetch manifest-only HyphAeon selection summaries for genes of an assembly.
 * @param accession - The assembly's accession.
 * @param signal - Aborts the request.
 * @returns The assembly's analyzed genes, or null if not found.
 */
export async function fetchAssemblySelection(
  accession: string,
  signal?: AbortSignal
): Promise<AssemblySelectionResponse | null> {
  try {
    return await apiClient.getAssemblySelection(accession, signal);
  } catch (error) {
    if (isNotFound(error)) return null;
    throw error;
  }
}

/**
 * Whether a request failed because the gene or assembly has no selection data.
 * @param error - Request error.
 * @returns True on 404 or 422.
 */
function isNotFound(error: unknown): boolean {
  return (
    error instanceof HTTPError &&
    (error.response.status === 404 || error.response.status === 422)
  );
}
