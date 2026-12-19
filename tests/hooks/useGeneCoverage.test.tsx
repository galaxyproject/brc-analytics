import { useGeneCoverage } from "@repo/shared/hooks/useGeneCoverage";
import { type GeneCoverage } from "@repo/shared/services/genes/types";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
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

const COVERAGE: GeneCoverage = {
  assemblyCount: 4,
  geneCount: 16364,
  genera: [],
  genusCount: 3,
  snapshot: { buildId: "test", update: null },
  species: [],
  speciesCount: 4,
};

/**
 * Render useGeneCoverage with a query client that doesn't retry.
 * @param enabled - Whether the hook fetches.
 * @returns The hook's result.
 */
function renderUseGeneCoverage(enabled = true): {
  current: ReturnType<typeof useGeneCoverage>;
} {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }): JSX.Element => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return renderHook(() => useGeneCoverage(enabled), { wrapper }).result;
}

beforeEach(() => mockGet.mockReset());

describe("useGeneCoverage", () => {
  it("asks for the gene data's coverage, and returns it", async () => {
    mockGet.mockReturnValue({ json: () => Promise.resolve(COVERAGE) });
    const result = renderUseGeneCoverage();
    await waitFor(() => expect(result.current).toEqual(COVERAGE));
    expect(mockGet).toHaveBeenCalledWith(
      "genes/coverage",
      expect.objectContaining({ retry: 0 })
    );
  });

  it("makes no request when disabled", () => {
    expect(renderUseGeneCoverage(false).current).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("is null when the request fails", async () => {
    mockGet.mockReturnValue({
      json: () => Promise.reject(new TypeError("Failed to fetch")),
    });
    const result = renderUseGeneCoverage();
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(result.current).toBeNull();
  });
});
