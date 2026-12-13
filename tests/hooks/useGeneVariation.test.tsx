import { useGeneVariation } from "@repo/shared/hooks/useGeneVariation";
import { fetchGeneVariation } from "@repo/shared/services/genes/api";
import { type GeneVariation } from "@repo/shared/services/genes/types";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { HTTPError } from "ky";
import { type JSX, type ReactNode } from "react";

// fetchGeneVariation tells "no alignment" from "unavailable" with instanceof, so the
// stub carries an error class of its own; the API client is built with
// ky.create.
const mockGet = jest.fn();
jest.mock("ky", () => {
  class StubHTTPError extends Error {
    response: { status: number };
    constructor(status: number) {
      super(`HTTP ${status}`);
      this.response = { status };
    }
  }
  return {
    HTTPError: StubHTTPError,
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
  };
});

const MockHTTPError = HTTPError as unknown as new (status: number) => Error;

const UID = "f0adadd3-973b-5c61-9e11-7c688b4e0895";
const VARIATION: GeneVariation = {
  between: [{ differs: [false, true], position: 264, residues: ["D", "A"] }],
  proteinLength: 2725,
  reference: "P01",
  separateOnly: [],
  separateStrains: [],
  sourceUrl: "https://example.test/archive.tar.gz",
  strains: ["P01", "Sal-I"],
};

/**
 * A ky response stub that resolves to the differences.
 * @returns An object shaped like ky's response promise.
 */
function found(): { json: () => Promise<unknown> } {
  return { json: () => Promise.resolve(VARIATION) };
}

/**
 * A ky response stub that rejects.
 * @param error - What the request rejects with.
 * @returns An object shaped like ky's response promise.
 */
function fails(error: Error): { json: () => Promise<never> } {
  return { json: () => Promise.reject(error) };
}

/**
 * Render useGeneVariation with a query client that doesn't retry.
 * @param geneUid - The gene UID to fetch.
 * @returns The hook's result.
 */
function renderUseGeneVariation(geneUid: string | undefined): {
  result: { current: ReturnType<typeof useGeneVariation> };
} {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }): JSX.Element => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return renderHook(() => useGeneVariation(geneUid), { wrapper });
}

beforeEach(() => mockGet.mockReset());

describe("fetchGeneVariation", () => {
  it("returns the differences", async () => {
    mockGet.mockReturnValue(found());
    await expect(fetchGeneVariation(UID)).resolves.toEqual(VARIATION);
    expect(mockGet).toHaveBeenCalledWith(
      `genes/${UID}/variation`,
      expect.anything()
    );
  });

  it.each([404, 422])("treats %i as no alignment", async (status) => {
    mockGet.mockReturnValue(fails(new MockHTTPError(status)));
    await expect(fetchGeneVariation(UID)).resolves.toBeNull();
  });

  it("throws on a 503", async () => {
    const error = new MockHTTPError(503);
    mockGet.mockReturnValue(fails(error));
    await expect(fetchGeneVariation(UID)).rejects.toBe(error);
  });
});

describe("useGeneVariation", () => {
  it("is null, without a request, until the UID is known", () => {
    const { result } = renderUseGeneVariation(undefined);
    expect(result.current).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("returns the differences", async () => {
    mockGet.mockReturnValue(found());
    const { result } = renderUseGeneVariation(UID);
    await waitFor(() => expect(result.current).toEqual(VARIATION));
  });

  it.each([
    ["the gene has no alignment", new MockHTTPError(404)],
    ["the alignments are unavailable", new MockHTTPError(503)],
    ["the API can't be reached", new TypeError("Failed to fetch")],
  ])("is null when %s", async (_, error) => {
    mockGet.mockReturnValue(fails(error));
    const { result } = renderUseGeneVariation(UID);
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(result.current).toBeNull();
  });
});
