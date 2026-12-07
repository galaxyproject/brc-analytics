import { createBrcTheme } from "@brc/theme/theme";
import { Synteny } from "@brc/views/EntityView/assembly/components/Synteny/synteny";
import { ThemeProvider } from "@mui/material";
import {
  type AssemblyAssetsResponse,
  type AssetBundle,
  type AssetFile,
} from "@repo/shared/services/assets/types";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { type JSX } from "react";
import { TextDecoder, TextEncoder } from "util";

const mockGet = jest.fn();
jest.mock("ky", () => ({
  __esModule: true,
  default: {
    // Delegate at call time: create() runs while this module is still
    // initialising, so naming the jest.fn() directly would hit the TDZ.
    create: (): unknown => ({
      get: (...args: unknown[]): unknown => mockGet(...args),
    }),
  },
}));

const mockUseFeatureFlag = jest.fn();
jest.mock(
  "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag",
  () => ({ useFeatureFlag: (): boolean => mockUseFeatureFlag() })
);

// JBrowse ships as ESM, which Jest won't load; the stub shows the pair the
// section asked the app to show under its dotplot, if any, and where the app
// reads the PAF.
jest.mock("next/dynamic", () => ({
  __esModule: true,
  default: (): ((props: {
    pafLocation: string;
    pair?: { other: string; self: string };
  }) => JSX.Element) =>
    function StubViewer({ pafLocation, pair }): JSX.Element {
      return (
        <div data-paf={pafLocation} data-testid="synteny-app">
          {pair ? `${pair.self} ${pair.other}` : ""}
        </div>
      );
    },
}));

// jsdom has none of these; the browser does. Each ResizeObserver's
// callback is kept so a test can report a resize.
const resizeCallbacks: Array<() => void> = [];
Object.assign(globalThis, {
  ResizeObserver: class {
    constructor(callback: () => void) {
      resizeCallbacks.push(callback);
    }
    disconnect(): void {}
    observe(): void {}
    unobserve(): void {}
  },
  TextDecoder,
  TextEncoder,
});
const BLOB_URL = "blob:http://localhost/the-paf";
URL.createObjectURL = jest.fn(() => BLOB_URL);

const PVP01 = "GCA_900093555.2";
const SALI = "GCF_000002415.2";
const PVW1 = "GCA_914969965.1";
const PVSY56 = "GCA_003402215.1";
const NAMES = { [PVP01]: "PvP01", [SALI]: "Salvador I" };

/**
 * A published file.
 * @param bundleId - The bundle publishing it.
 * @param filename - Its filename.
 * @param datatype - Its Galaxy datatype.
 * @returns The file.
 */
function file(bundleId: string, filename: string, datatype: string): AssetFile {
  return {
    datatype,
    filename,
    index: null,
    role: filename.split(".")[0],
    size: 1,
    stable_url: `/api/v1/assets/files/bundles/${bundleId}/${filename}`,
    url: `http://localhost:8080/api/datasets/${bundleId}/display?to_ext=${datatype}`,
  };
}

/**
 * A comparison entry for PvP01's alignment with another assembly.
 * @param comparedTo - The compared assembly.
 * @param side - Which side the requested accession is.
 * @returns The entry.
 */
function comparison(
  comparedTo: string,
  side: "assembly" | "compared_to"
): AssemblyAssetsResponse["producers"][0] {
  const bundleId = `ga-${comparedTo}`;
  const bundle: AssetBundle = {
    bundle_id: bundleId,
    files: [file(bundleId, "alignment.paf", "paf")],
    producer: { id: "genome-alignment", version: 1 },
    published_at: "2026-11-25T01:26:19Z",
    ro_crate: file(bundleId, "ro-crate.zip", "zip"),
    subject: { assembly: PVP01, compared_to: comparedTo },
  };
  return {
    assembly: PVP01,
    bundles: [bundle],
    compared_to: comparedTo,
    latest: bundleId,
    producer: "genome-alignment",
    side,
  };
}

// Sal-I (query) against PvP01 (target).
const PAF = [
  "NC_009919.1\t3120417\t0\t3000000\t+\tLT635625.2\t3153402\t0\t3000000\t2900000\t3000000\t60",
  "NC_009918.1\t2066432\t0\t2000000\t+\tLT635624.2\t2083024\t0\t2000000\t1900000\t2000000\t60",
].join("\n");

/**
 * Render the section under the site theme, with a query client that
 * doesn't retry.
 * @param accession - The page's assembly.
 * @returns The render result's container and the query client.
 */
function renderSection(accession: string): {
  container: HTMLElement;
  queryClient: QueryClient;
} {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const { container } = render(
    <ThemeProvider theme={createBrcTheme()}>
      <QueryClientProvider client={queryClient}>
        <Synteny accession={accession} />
      </QueryClientProvider>
    </ThemeProvider>
  );
  return { container, queryClient };
}

/**
 * A ky response stub.
 * @param body - What the request resolves to, or an Error it rejects with.
 * @returns An object shaped like ky's response promise.
 */
function respond(body: unknown): { json: () => Promise<unknown> } {
  if (body instanceof Error) {
    return { json: () => Promise.reject(body) };
  }
  return { json: () => Promise.resolve(body) };
}

/**
 * An assets API response stub carrying the fixture assembly names by default.
 * @param body - Assembly assets response fields.
 * @returns An object shaped like ky's response promise.
 */
function respondAssets(body: Record<string, unknown>): {
  json: () => Promise<unknown>;
} {
  return respond({ assembly_names: NAMES, ...body });
}

/**
 * A fetch response streaming text in two pieces, cut mid-line.
 * @param text - The body.
 * @returns An object shaped like fetch's response.
 */
function streamed(text: string): { body: ReadableStream; ok: true } {
  const bytes = new TextEncoder().encode(text);
  const pieces = [bytes.slice(0, 50), bytes.slice(50)];
  return {
    body: {
      getReader: () => ({
        read: async (): Promise<ReadableStreamReadResult<Uint8Array>> => {
          const value = pieces.shift();
          return value
            ? { done: false, value }
            : { done: true, value: undefined };
        },
      }),
    } as unknown as ReadableStream,
    ok: true,
  };
}

const mockFetch = jest.fn();
const realFetch = global.fetch;

afterAll(() => {
  global.fetch = realFetch;
});

beforeEach(() => {
  mockGet.mockReset();
  mockFetch.mockReset();
  mockFetch.mockImplementation(async () => streamed(PAF));
  global.fetch = mockFetch;
  mockUseFeatureFlag.mockReturnValue(true);
  resizeCallbacks.length = 0;
});

describe("Synteny", () => {
  it("lists PvP01's comparisons and shows the first", async () => {
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [comparison(SALI, "assembly"), comparison(PVW1, "assembly")],
      })
    );
    renderSection(PVP01);
    expect(await screen.findByText("Synteny")).toBeTruthy();
    const picker = screen.getByRole("combobox", {
      name: `Compare PvP01 (${PVP01}) with`,
    });
    expect(picker.textContent).toBe(`Salvador I (${SALI})`);
    // One app, for the dotplot and the linear view under it, reading the
    // copy of the PAF the section fetched rather than fetching it again.
    expect(await screen.findAllByTestId("synteny-app")).toHaveLength(1);
    expect(screen.getByTestId("synteny-app").dataset.paf).toBe(BLOB_URL);
    // PvP01 on top, its longest sequence with its best match.
    await waitFor(() =>
      expect(screen.getByTestId("synteny-app").textContent).toBe(
        "LT635625.2 NC_009919.1"
      )
    );
    expect(mockFetch.mock.calls).toEqual([
      [
        `http://localhost:8080/api/datasets/ga-${SALI}/display?to_ext=paf`,
        expect.anything(),
      ],
    ]);
    expect(screen.getByRole("link", { name: "alignment.paf" })).toHaveProperty(
      "href",
      `http://localhost/api/v1/assets/files/bundles/ga-${SALI}/alignment.paf`
    );
  });

  it("shows the comparison from the compared side on Sal-I's page", async () => {
    mockGet.mockReturnValue(
      respondAssets({
        accession: SALI,
        producers: [comparison(SALI, "compared_to")],
      })
    );
    renderSection(SALI);
    const picker = await screen.findByRole("combobox", {
      name: `Compare Salvador I (${SALI}) with`,
    });
    expect(picker.textContent).toBe(`PvP01 (${PVP01})`);
    await waitFor(() =>
      expect(screen.getByTestId("synteny-app").textContent).toBe(
        "NC_009919.1 LT635625.2"
      )
    );
  });

  it("still shows the dotplot when the PAF can't be read", async () => {
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [comparison(SALI, "assembly")],
      })
    );
    mockFetch.mockResolvedValue({ ok: false, status: 404 });
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      renderSection(PVP01);
      expect(await screen.findByTestId("synteny-app")).toBeTruthy();
      await waitFor(() => expect(consoleWarn).toHaveBeenCalled());
      // No pair, so the app keeps to its dotplot, and there's nothing to pick.
      expect(screen.getByTestId("synteny-app").textContent).toBe("");
      // JBrowse tries the Galaxy URL itself.
      expect(screen.getByTestId("synteny-app").dataset.paf).toBe(
        `http://localhost:8080/api/datasets/ga-${SALI}/display?to_ext=paf`
      );
      expect(
        screen.queryByRole("combobox", { name: `PvP01 (${PVP01}) sequence` })
      ).toBeNull();
    } finally {
      consoleWarn.mockRestore();
    }
  });

  it("says which line of a malformed PAF it can't read, and draws none of it", async () => {
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [comparison(SALI, "assembly")],
      })
    );
    mockFetch.mockImplementation(async () =>
      streamed([PAF, "NC_009917.1\t1000"].join("\n"))
    );
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      renderSection(PVP01);
      expect(
        await screen.findByText(
          "This alignment can't be shown: line 3 has 2 columns, not the 12 a PAF line has."
        )
      ).toBeTruthy();
      expect(consoleWarn).toHaveBeenCalled();
      // Neither JBrowse nor the pickers get a file known to be bad, but it
      // can still be downloaded.
      expect(screen.queryByTestId("synteny-app")).toBeNull();
      expect(
        screen.queryByRole("combobox", { name: `PvP01 (${PVP01}) sequence` })
      ).toBeNull();
      expect(screen.getByRole("link", { name: "alignment.paf" })).toBeTruthy();
    } finally {
      consoleWarn.mockRestore();
    }
  });

  it("renders nothing for an assembly with no comparisons", async () => {
    // A producer that compares nothing, like read-coverage.
    const producers = [
      { ...comparison(SALI, "assembly"), compared_to: null, producer: "rc" },
    ];
    mockGet.mockReturnValue(respondAssets({ accession: PVP01, producers }));
    const { container, queryClient } = renderSection(PVP01);
    await waitFor(() =>
      expect(
        queryClient.getQueryState(["assembly-assets", PVP01])?.status
      ).toBe("success")
    );
    expect(container.innerHTML).toBe("");
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("renders nothing, and asks for nothing, with the flag off", () => {
    mockUseFeatureFlag.mockReturnValue(false);
    const { container } = renderSection(PVP01);
    expect(container.innerHTML).toBe("");
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("renders nothing when the API can't be reached", async () => {
    const error = new TypeError("Failed to fetch");
    mockGet.mockReturnValue(respond(error));
    const consoleWarn = jest
      .spyOn(console, "warn")
      .mockImplementation(() => undefined);
    try {
      const { container } = renderSection(PVP01);
      await waitFor(() => expect(consoleWarn).toHaveBeenCalled());
      expect(container.innerHTML).toBe("");
    } finally {
      consoleWarn.mockRestore();
    }
  });
});

describe("Synteny's pickers", () => {
  it("switch the comparison and the sequence pair", async () => {
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [comparison(SALI, "assembly"), comparison(PVW1, "assembly")],
      })
    );
    renderSection(PVP01);
    // This assembly's other sequence brings its own best match.
    fireEvent.mouseDown(
      await screen.findByRole("combobox", { name: `PvP01 (${PVP01}) sequence` })
    );
    fireEvent.click(screen.getByRole("option", { name: /^LT635624.2/ }));
    expect(screen.getByTestId("synteny-app").textContent).toBe(
      "LT635624.2 NC_009918.1"
    );
    // Another comparison reads its own PAF.
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: `Compare PvP01 (${PVP01}) with` })
    );
    fireEvent.click(screen.getByRole("option", { name: PVW1 }));
    await waitFor(() =>
      expect(mockFetch).toHaveBeenCalledWith(
        `http://localhost:8080/api/datasets/ga-${PVW1}/display?to_ext=paf`,
        expect.anything()
      )
    );
    // And starts from its own default pair, not the one picked in the last.
    await waitFor(() =>
      expect(screen.getByTestId("synteny-app").textContent).toBe(
        "LT635625.2 NC_009919.1"
      )
    );
  });

  it("switch the other assembly's sequence, keeping this one's", async () => {
    // PvP01's LT635625.2 matches two of Sal-I's sequences.
    mockFetch.mockImplementation(async () =>
      streamed(
        [
          PAF,
          "NC_009918.1\t2066432\t0\t500000\t+\tLT635625.2\t3153402\t0\t500000\t400000\t500000\t60",
        ].join("\n")
      )
    );
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [comparison(SALI, "assembly")],
      })
    );
    renderSection(PVP01);
    await waitFor(() =>
      expect(screen.getByTestId("synteny-app").textContent).toBe(
        "LT635625.2 NC_009919.1"
      )
    );
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: `Salvador I (${SALI}) sequence` })
    );
    fireEvent.click(screen.getByRole("option", { name: /^NC_009918.1/ }));
    expect(screen.getByTestId("synteny-app").textContent).toBe(
      "LT635625.2 NC_009918.1"
    );
  });

  it("keep the section's height while another comparison loads", async () => {
    // Remounting JBrowse empties the section for a while; if it shrank, the
    // browser would pull the page's scroll position up with it.
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [comparison(SALI, "assembly"), comparison(PVW1, "assembly")],
      })
    );
    let height = 900;
    const offsetHeight = jest
      .spyOn(HTMLElement.prototype, "offsetHeight", "get")
      .mockImplementation(() => height);
    try {
      renderSection(PVP01);
      await screen.findByTestId("synteny-app");
      const held = screen.getByText("Synteny").parentElement
        ?.lastElementChild as HTMLElement;
      expect(held.style.minHeight).toBe("");
      // The next PAF is still arriving, so its view is shorter for now.
      mockFetch.mockImplementation(() => new Promise(() => {}));
      fireEvent.mouseDown(
        screen.getByRole("combobox", { name: `Compare PvP01 (${PVP01}) with` })
      );
      fireEvent.click(screen.getByRole("option", { name: PVW1 }));
      expect(held.style.minHeight).toBe("900px");
      height = 300;
      act(() => resizeCallbacks.forEach((callback) => callback()));
      expect(held.style.minHeight).toBe("900px");
      height = 900;
      act(() => resizeCallbacks.forEach((callback) => callback()));
      expect(held.style.minHeight).toBe("");
    } finally {
      offsetHeight.mockRestore();
    }
  });

  it("keep the height through a second switch before the first loads", async () => {
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [
          comparison(SALI, "assembly"),
          comparison(PVW1, "assembly"),
          comparison(PVSY56, "assembly"),
        ],
      })
    );
    let height = 900;
    const offsetHeight = jest
      .spyOn(HTMLElement.prototype, "offsetHeight", "get")
      .mockImplementation(() => height);
    try {
      renderSection(PVP01);
      await screen.findByTestId("synteny-app");
      const held = screen.getByText("Synteny").parentElement
        ?.lastElementChild as HTMLElement;
      mockFetch.mockImplementation(() => new Promise(() => {}));
      const pick = (accession: string): void => {
        fireEvent.mouseDown(
          screen.getByRole("combobox", {
            name: `Compare PvP01 (${PVP01}) with`,
          })
        );
        fireEvent.click(screen.getByRole("option", { name: accession }));
      };
      pick(PVW1);
      // Still loading, so the content is short when the next switch comes.
      height = 300;
      pick(PVSY56);
      expect(held.style.minHeight).toBe("900px");
    } finally {
      offsetHeight.mockRestore();
    }
  });

  it("start over on the other assembly's page", async () => {
    // Both pages list the same bundle, so a client-side move back to a
    // page whose assets are cached must not carry a pair chosen from the
    // other side.
    mockGet.mockImplementation((path: string) =>
      respondAssets(
        path.endsWith(SALI)
          ? { accession: SALI, producers: [comparison(SALI, "compared_to")] }
          : { accession: PVP01, producers: [comparison(SALI, "assembly")] }
      )
    );
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const page = (accession: string): JSX.Element => (
      <ThemeProvider theme={createBrcTheme()}>
        <QueryClientProvider client={queryClient}>
          <Synteny accession={accession} />
        </QueryClientProvider>
      </ThemeProvider>
    );
    const { rerender } = render(page(SALI));
    await screen.findByRole("combobox", {
      name: `Salvador I (${SALI}) sequence`,
    });
    rerender(page(PVP01));
    fireEvent.mouseDown(
      await screen.findByRole("combobox", { name: `PvP01 (${PVP01}) sequence` })
    );
    fireEvent.click(screen.getByRole("option", { name: /^LT635624.2/ }));
    expect(screen.getByTestId("synteny-app").textContent).toBe(
      "LT635624.2 NC_009918.1"
    );
    rerender(page(SALI));
    await screen.findByRole("combobox", {
      name: `Salvador I (${SALI}) sequence`,
    });
    expect(screen.getByTestId("synteny-app").textContent).toBe(
      "NC_009919.1 LT635625.2"
    );
  });

  it("names the compared assembly by accession when it has no name", async () => {
    mockGet.mockReturnValue(
      respondAssets({
        accession: PVP01,
        producers: [comparison(PVW1, "assembly")],
      })
    );
    renderSection(PVP01);
    const section = (await screen.findByText("Synteny")).parentElement;
    expect(
      within(section as HTMLElement).getByRole("combobox", {
        name: `Compare PvP01 (${PVP01}) with`,
      }).textContent
    ).toBe(PVW1);
  });

  it("falls back to bare accessions when assembly_names is omitted", async () => {
    mockGet.mockReturnValue(
      respond({ accession: PVP01, producers: [comparison(SALI, "assembly")] })
    );
    renderSection(PVP01);
    const section = (await screen.findByText("Synteny")).parentElement;
    expect(
      within(section as HTMLElement).getByRole("combobox", {
        name: `Compare ${PVP01} with`,
      }).textContent
    ).toBe(SALI);
    expect(
      await within(section as HTMLElement).findByRole("combobox", {
        name: `${PVP01} sequence`,
      })
    ).toBeTruthy();
  });
});
