import { useGeneSearch } from "@repo/shared/hooks/useGeneSearch";
import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import {
  type GeneSearchLimit,
  type GeneSearchResult,
} from "@repo/shared/services/genes/types";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { type JSX, type ReactNode } from "react";

// The API client is built with ky.create; its get is this stub.
const mockGet = jest.fn();
jest.mock("ky", () => ({
  __esModule: true,
  default: {
    // Delegate at call time: create() runs while this module is still
    // initialising, so naming the jest.fn() directly would hit the TDZ.
    create: (): unknown => ({
      delete: jest.fn(),
      get: (...args: unknown[]): unknown => mockGet(...args),
      post: jest.fn(),
    }),
  },
}));

const RESULT = { locusTag: "PF3D7_1133400" } as GeneSearchResult;

/**
 * A ky response stub that resolves to a search response.
 * @param truncated - Whether more genes matched.
 * @returns An object shaped like ky's response promise.
 */
function found(truncated = false): { json: () => Promise<unknown> } {
  return {
    json: () =>
      Promise.resolve({
        assemblyCount: 2,
        query: "apical membrane",
        results: [RESULT],
        snapshot: {},
        total: 264,
        truncated,
      }),
  };
}

const PLASMODIUM: GeneSearchLimit = {
  name: "Plasmodium",
  rank: GENE_SEARCH_LIMIT_RANK.GENUS,
};

const P_VIVAX: GeneSearchLimit = {
  name: "Plasmodium vivax",
  rank: GENE_SEARCH_LIMIT_RANK.SPECIES,
};

/**
 * Render useGeneSearch with a query client that doesn't retry.
 * @param query - The search.
 * @param limit - The genus or species to search in.
 * @returns The hook's result, and a rerender with another limit.
 */
function renderUseGeneSearch(
  query: string,
  limit: GeneSearchLimit | null = null
): {
  current: ReturnType<typeof useGeneSearch>;
  rerender: (limit: GeneSearchLimit | null) => void;
} {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }): JSX.Element => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  const { rerender, result } = renderHook(
    ({ shown }) => useGeneSearch(query, shown),
    { initialProps: { shown: limit }, wrapper }
  );
  return {
    get current(): ReturnType<typeof useGeneSearch> {
      return result.current;
    },
    rerender: (shown) => rerender({ shown }),
  };
}

beforeEach(() => mockGet.mockReset());

describe("useGeneSearch", () => {
  it("is idle, without a request, for no search", () => {
    expect(renderUseGeneSearch("").current).toEqual({ status: "idle" });
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("asks for up to 50 genes, and returns them with the words the API searched", async () => {
    mockGet.mockReturnValue(found(true));
    const result = renderUseGeneSearch("Apical, membrane of");
    await waitFor(() =>
      expect(result.current).toEqual({
        assemblyCount: 2,
        results: [RESULT],
        searched: "apical membrane",
        status: "found",
        total: 264,
        truncated: true,
      })
    );
    expect(mockGet).toHaveBeenCalledWith(
      "genes/search",
      expect.objectContaining({
        searchParams: { limit: 50, q: "Apical, membrane of" },
      })
    );
  });

  it.each<[string, GeneSearchLimit, Record<string, string>]>([
    ["a genus", PLASMODIUM, { genus: "Plasmodium" }],
    ["a species", P_VIVAX, { species: "Plasmodium vivax" }],
  ])("sends a limit to %s", async (_, limit, param) => {
    mockGet.mockReturnValue(found());
    const result = renderUseGeneSearch("ama", limit);
    await waitFor(() => expect(result.current.status).toBe("found"));
    expect(mockGet).toHaveBeenCalledWith(
      "genes/search",
      expect.objectContaining({
        searchParams: { limit: 50, q: "ama", ...param },
      })
    );
  });

  it("searches again when the limit changes", async () => {
    mockGet.mockReturnValue(found());
    const result = renderUseGeneSearch("ama", PLASMODIUM);
    await waitFor(() => expect(result.current.status).toBe("found"));
    result.rerender(P_VIVAX);
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
    expect(mockGet).toHaveBeenLastCalledWith(
      "genes/search",
      expect.objectContaining({
        searchParams: { limit: 50, q: "ama", species: "Plasmodium vivax" },
      })
    );
  });

  it.each([
    ["more than 10 words", Array(11).fill("ama").join(" ")],
    ["more than 200 characters", "a".repeat(201)],
  ])("is invalid, without a request, for %s", (_, query) => {
    expect(renderUseGeneSearch(query).current).toEqual({ status: "invalid" });
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("is unavailable when the request fails, until a retry answers", async () => {
    mockGet.mockReturnValue({
      json: () => Promise.reject(new TypeError("Failed to fetch")),
    });
    const result = renderUseGeneSearch("ama");
    await waitFor(() => expect(result.current.status).toBe("unavailable"));
    // The retry's answer is held back, so the hook can be seen loading.
    let answer: ((value: unknown) => void) | undefined;
    mockGet.mockReturnValue({
      json: () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    });
    act(() => {
      if (result.current.status === "unavailable") result.current.retry();
    });
    await waitFor(() => expect(result.current).toEqual({ status: "loading" }));
    await act(async () => {
      answer?.({
        assemblyCount: 1,
        query: "ama",
        results: [RESULT],
        snapshot: {},
        total: 1,
        truncated: false,
      });
    });
    await waitFor(() => expect(result.current.status).toBe("found"));
    expect(mockGet).toHaveBeenCalledTimes(2);
  });
});
