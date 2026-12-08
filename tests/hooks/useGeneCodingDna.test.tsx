import { useGeneCodingDna } from "@repo/shared/hooks/useGeneCodingDna";
import {
  type Gene,
  type GeneCodingDna,
} from "@repo/shared/services/genes/types";
import {
  focusManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { HTTPError } from "ky";
import { type JSX, type ReactNode } from "react";

// The gene API's functions tell "not found" from "unavailable" with instanceof, so the stub
// carries an error class of its own; the API client is built with ky.create.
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

const UID = "d9049485-ed74-5455-98c2-5dc13eef544a";
const GENE = { geneUid: UID, locusTag: "PF3D7_1133400" } as Gene;
const CODING_DNA: GeneCodingDna = { dna: "ATG", geneUid: UID };

/**
 * Answer the hook's two requests.
 * @param gene - The gene response, or the error it fails with.
 * @param codingDna - The coding DNA response, or the error it fails with.
 */
function answer(gene: Error | object, codingDna: Error | object): void {
  mockGet.mockImplementation((url: string) => {
    const body = url === `genes/${UID}/coding-dna` ? codingDna : gene;
    return {
      json: (): Promise<unknown> =>
        body instanceof Error ? Promise.reject(body) : Promise.resolve(body),
    };
  });
}

/**
 * Render useGeneCodingDna with a query client that doesn't retry.
 * @returns The hook's result.
 */
function renderUseGeneCodingDna(): {
  current: ReturnType<typeof useGeneCodingDna>;
} {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }): JSX.Element => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return renderHook(() => useGeneCodingDna(UID), { wrapper }).result;
}

beforeEach(() => mockGet.mockReset());

describe("useGeneCodingDna", () => {
  it("is loading, then the gene and its coding DNA", async () => {
    answer({ gene: GENE, snapshot: {} }, CODING_DNA);
    const result = renderUseGeneCodingDna();
    expect(result.current).toEqual({ status: "loading" });
    await waitFor(() =>
      expect(result.current).toEqual({
        codingDna: CODING_DNA,
        gene: GENE,
        status: "found",
      })
    );
  });

  it.each<[string, Error | object, Error | object]>([
    ["the gene doesn't exist", new MockHTTPError(404), new MockHTTPError(404)],
    ["it has no coding DNA", { gene: GENE }, new MockHTTPError(404)],
    ["the gene can't be loaded", new MockHTTPError(503), CODING_DNA],
    ["the DNA can't be loaded", { gene: GENE }, new MockHTTPError(503)],
  ])("is unavailable when %s", async (_, gene, codingDna) => {
    answer(gene, codingDna);
    const result = renderUseGeneCodingDna();
    await waitFor(() =>
      expect(result.current).toEqual({ status: "unavailable" })
    );
  });

  it("stays unavailable when the reader comes back to the tab", async () => {
    answer({ gene: GENE }, new MockHTTPError(503));
    const result = renderUseGeneCodingDna();
    await waitFor(() =>
      expect(result.current).toEqual({ status: "unavailable" })
    );
    answer({ gene: GENE }, CODING_DNA);
    const requests = mockGet.mock.calls.length;
    await act(async () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    focusManager.setFocused(undefined);
    expect(mockGet).toHaveBeenCalledTimes(requests);
    expect(result.current).toEqual({ status: "unavailable" });
  });
});
