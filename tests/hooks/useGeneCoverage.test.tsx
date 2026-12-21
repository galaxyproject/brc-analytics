import { useGeneCoverage } from "@repo/shared/hooks/useGeneCoverage";
import { type GeneCoverage } from "@repo/shared/services/genes/types";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import "@testing-library/jest-dom";
import { renderHook, screen, waitFor } from "@testing-library/react";
import { Component, type JSX, type ReactNode } from "react";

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
 * Shows an error thrown below it, as the site's error boundary catches one.
 */
class Boundary extends Component<{ children: ReactNode }, { error: string }> {
  state = { error: "" };

  static getDerivedStateFromError(error: Error): { error: string } {
    return { error: error.message };
  }

  render(): ReactNode {
    return this.state.error || this.props.children;
  }
}

/**
 * A query client that doesn't retry.
 * @returns The client.
 */
function newQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

/**
 * Render useGeneCoverage inside an error boundary.
 * @param enabled - Whether the hook fetches.
 * @param queryClient - The query client; a new one that doesn't retry by
 * default.
 * @returns The hook's result, and a function that unmounts it.
 */
function renderUseGeneCoverage(
  enabled = true,
  queryClient = newQueryClient()
): {
  result: { current: ReturnType<typeof useGeneCoverage> };
  unmount: () => void;
} {
  const wrapper = ({ children }: { children: ReactNode }): JSX.Element => (
    <QueryClientProvider client={queryClient}>
      <Boundary>{children}</Boundary>
    </QueryClientProvider>
  );
  return renderHook(() => useGeneCoverage(enabled), { wrapper });
}

beforeEach(() => mockGet.mockReset());
afterEach(() => jest.restoreAllMocks());

describe("useGeneCoverage", () => {
  it("asks for the gene data's coverage, and returns it", async () => {
    mockGet.mockReturnValue({ json: () => Promise.resolve(COVERAGE) });
    const { result } = renderUseGeneCoverage();
    await waitFor(() => expect(result.current).toEqual(COVERAGE));
    expect(mockGet).toHaveBeenCalledWith(
      "genes/coverage",
      expect.objectContaining({ retry: 0 })
    );
  });

  it("makes no request when disabled", () => {
    expect(renderUseGeneCoverage(false).result.current).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("is null until the coverage loads", () => {
    mockGet.mockReturnValue({ json: () => new Promise(() => undefined) });
    expect(renderUseGeneCoverage().result.current).toBeNull();
  });

  it("throws to the error boundary when the request fails", async () => {
    // React logs the error the boundary catches.
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    mockGet.mockReturnValue({
      json: () => Promise.reject(new TypeError("Failed to fetch")),
    });
    renderUseGeneCoverage();
    expect(await screen.findByText("Failed to fetch")).toBeInTheDocument();
  });

  it("asks again when the page next opens after a failure", async () => {
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    mockGet.mockReturnValue({
      json: () => Promise.reject(new TypeError("Failed to fetch")),
    });
    const queryClient = newQueryClient();
    const { unmount } = renderUseGeneCoverage(true, queryClient);
    expect(await screen.findByText("Failed to fetch")).toBeInTheDocument();
    unmount();
    mockGet.mockReturnValue({ json: () => Promise.resolve(COVERAGE) });
    const { result } = renderUseGeneCoverage(true, queryClient);
    await waitFor(() => expect(result.current).toEqual(COVERAGE));
    expect(mockGet).toHaveBeenCalledTimes(2);
  });
});
