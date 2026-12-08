import { apiClient } from "@repo/shared/services/api-client/api-client";
import { HTTPError } from "ky";
import {
  type BionymClaims,
  type BionymGraph,
  type Gene,
  type GeneCodingDna,
} from "./types";

export type GeneResult =
  | { gene: Gene; status: "found" }
  | { status: "not_found" };

/**
 * Fetch one gene from the gene API.
 * @param geneUid - The gene's UID.
 * @param signal - Aborts the request.
 * @returns The gene, or not_found when the API doesn't have it.
 * @throws When the API, or its gene data, can't be reached.
 */
export async function fetchGene(
  geneUid: string,
  signal?: AbortSignal
): Promise<GeneResult> {
  try {
    const { gene } = await apiClient.getGene(geneUid, signal);
    return { gene, status: "found" };
  } catch (error) {
    if (isNotFound(error)) return { status: "not_found" };
    throw error;
  }
}

/**
 * Fetch a gene's coding DNA.
 * @param geneUid - The gene's UID.
 * @param signal - Aborts the request.
 * @returns The coding DNA, or null when the gene has none.
 * @throws When the API, or its gene data, can't be reached.
 */
export async function fetchGeneCodingDna(
  geneUid: string,
  signal?: AbortSignal
): Promise<GeneCodingDna | null> {
  return nullIfNotFound(apiClient.getGeneCodingDna(geneUid, signal));
}

/**
 * Fetch the claims in a gene's BioNym graph.
 * @param geneUid - The gene's UID.
 * @param signal - Aborts the request.
 * @returns The claims, or null when the gene has no BioNym graph.
 * @throws When the API can't be reached.
 */
export async function fetchGeneBionym(
  geneUid: string,
  signal?: AbortSignal
): Promise<BionymClaims | null> {
  return nullIfNotFound(apiClient.getGeneBionym(geneUid, signal));
}

/**
 * Fetch a gene's BioNym graph.
 * @param geneUid - The gene's UID.
 * @param signal - Aborts the request.
 * @returns The graph, or null when the gene has no BioNym graph.
 * @throws When the API can't be reached.
 */
export async function fetchGeneBionymGraph(
  geneUid: string,
  signal?: AbortSignal
): Promise<BionymGraph | null> {
  return nullIfNotFound(apiClient.getGeneBionymGraph(geneUid, signal));
}

/**
 * Whether a gene API request failed because what it asked for doesn't exist.
 * @param error - The request's error.
 * @returns True for a 404, or a 422: a UID that isn't a UUID, which no gene has.
 */
function isNotFound(error: unknown): boolean {
  return (
    error instanceof HTTPError &&
    (error.response.status === 404 || error.response.status === 422)
  );
}

/**
 * A gene API response, or null when what was asked for doesn't exist.
 * @param request - The request.
 * @returns The response, or null.
 * @throws When the request fails for another reason.
 */
async function nullIfNotFound<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (isNotFound(error)) return null;
    throw error;
  }
}
