import { API_BASE_URL } from "@repo/shared/config/api";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { waitForBrowserId } from "@repo/shared/services/assistant-api-client";
import {
  type BionymClaims,
  type BionymGraph,
  type GeneCoverage,
  type GeneResponse,
  type GeneSearchLimit,
  type GeneSearchResponse,
} from "@repo/shared/services/genes/types";
import ky, { type HTTPError } from "ky";
import type {
  FavoriteResponse,
  LoganSearchPage,
  SavedAnalysisDetail,
  SavedAnalysisRestoreResponse,
  SavedAnalysisSummary,
  UserMeResponse,
  WorkflowRunCreateRequest,
  WorkflowRunResponse,
} from "./types";

const httpClient = ky.create({
  credentials: "include",
  hooks: {
    beforeError: [
      (error): HTTPError => {
        const { response } = error;
        if (response && response.body) {
          error.name = "APIError";
          error.message = `${response.status}: ${response.statusText}`;
        }
        return error;
      },
    ],
  },
  prefixUrl: API_BASE_URL,
  timeout: 30000,
});

export const apiClient = {
  createFavorite: async (
    entity_id: string,
    entity_type: string
  ): Promise<FavoriteResponse> => {
    return httpClient
      .post("favorites", { json: { entity_id, entity_type } })
      .json();
  },

  createWorkflowRun: async (
    payload: WorkflowRunCreateRequest
  ): Promise<WorkflowRunResponse> => {
    return httpClient.post("workflow_runs", { json: payload }).json();
  },

  deleteFavorite: async (
    entity_id: string,
    entity_type: string
  ): Promise<void> => {
    await httpClient.delete(`favorites/${entity_type}/${entity_id}`);
  },

  deleteSavedAnalysis: async (id: string): Promise<void> => {
    await httpClient.delete(`saved_analyses/${id}`);
  },

  getAssemblyAssets: async (
    accession: string,
    signal?: AbortSignal
  ): Promise<AssemblyAssetsResponse> => {
    // ky doesn't retry; useAssemblyAssets's query does.
    return httpClient
      .get(`assets/assemblies/${encodeURIComponent(accession)}`, {
        retry: 0,
        signal,
      })
      .json();
  },

  getFavorites: async (entity_type?: string): Promise<FavoriteResponse[]> => {
    return httpClient
      .get("favorites", {
        searchParams: entity_type ? { entity_type } : undefined,
      })
      .json();
  },

  getGene: async (
    geneUid: string,
    signal?: AbortSignal
  ): Promise<GeneResponse> => {
    // ky doesn't retry; useGene's query does, before showing "unavailable".
    return httpClient
      .get(`genes/${encodeURIComponent(geneUid)}`, { retry: 0, signal })
      .json();
  },

  getGeneBionym: async (
    geneUid: string,
    signal?: AbortSignal
  ): Promise<BionymClaims> => {
    // ky doesn't retry; useGeneBionym's query does.
    return httpClient
      .get(`genes/${encodeURIComponent(geneUid)}/bionym`, {
        retry: 0,
        signal,
      })
      .json();
  },

  getGeneBionymGraph: async (
    geneUid: string,
    signal?: AbortSignal
  ): Promise<BionymGraph> => {
    // ky doesn't retry; useGeneBionymGraph's query does.
    return httpClient
      .get(`genes/${encodeURIComponent(geneUid)}/bionym/graph`, {
        retry: 0,
        signal,
      })
      .json();
  },

  getGeneCoverage: async (signal?: AbortSignal): Promise<GeneCoverage> => {
    // ky doesn't retry; useGeneCoverage's query does.
    return httpClient.get("genes/coverage", { retry: 0, signal }).json();
  },

  getLoganSearches: async (
    offset = 0,
    limit = 20
  ): Promise<LoganSearchPage> => {
    return httpClient
      .get("user/logan_searches", { searchParams: { limit, offset } })
      .json();
  },

  getSavedAnalyses: async (): Promise<SavedAnalysisSummary[]> => {
    return httpClient.get("saved_analyses").json();
  },

  getSavedAnalysis: async (id: string): Promise<SavedAnalysisDetail> => {
    return httpClient.get(`saved_analyses/${id}`).json();
  },

  getUser: async (): Promise<UserMeResponse> => {
    return httpClient.get("user/me").json();
  },

  getWorkflowRuns: async (): Promise<WorkflowRunResponse[]> => {
    return httpClient.get("workflow_runs").json();
  },

  openSavedAnalysis: async (
    id: string
  ): Promise<SavedAnalysisRestoreResponse> => {
    // Opening binds the restored session to this browser.
    await waitForBrowserId();
    return httpClient.post(`saved_analyses/${id}/open`).json();
  },

  searchGenes: async (
    q: string,
    limit: number,
    searchLimit: GeneSearchLimit | null,
    signal?: AbortSignal
  ): Promise<GeneSearchResponse> => {
    const searchParams = searchLimit
      ? { limit, q, [searchLimit.rank]: searchLimit.name }
      : { limit, q };
    // ky doesn't retry; useGeneSearch's query does.
    return httpClient
      .get("genes/search", { retry: 0, searchParams, signal })
      .json();
  },
};
