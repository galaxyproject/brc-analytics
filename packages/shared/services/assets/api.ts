import { apiClient } from "@repo/shared/services/api-client/api-client";
import { type AssemblyAssetsResponse } from "./types";

/**
 * Fetch the asset bundles published for an assembly.
 * @param accession - The assembly's accession, e.g. GCF_009858895.2.
 * @param signal - Aborts the request.
 * @returns The assembly's bundles by producer; an assembly with none has no
 * producers.
 * @throws When the API can't be reached, or rejects the accession.
 */
export async function fetchAssemblyAssets(
  accession: string,
  signal?: AbortSignal
): Promise<AssemblyAssetsResponse> {
  return apiClient.getAssemblyAssets(accession, signal);
}
