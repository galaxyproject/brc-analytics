import { JBrowseView } from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/jbrowseView";
import { type JBrowseConfig } from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/types";
import { openFirstSequence } from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/utils";
import { render, waitFor } from "@testing-library/react";
import { type JSX, StrictMode } from "react";

/**
 * A stand-in for JBrowse's view state, recording what the site asks of it.
 */
interface FakeState {
  session: {
    assemblyManager: { waitForAssembly: jest.Mock };
    view: { navToLocString: jest.Mock; showTrack: jest.Mock };
  };
}

const mockCreateViewState = jest.fn();
const mockShown: unknown[] = [];

// JBrowse exports only ESM, which Jest can't resolve, so the mock is
// virtual; the wrapper's own calls are what's under test.
jest.mock(
  "@jbrowse/react-linear-genome-view2",
  () => ({
    JBrowseLinearGenomeView: ({
      viewState,
    }: {
      viewState: unknown;
    }): JSX.Element => {
      mockShown.push(viewState);
      return <div data-testid="jbrowse" />;
    },
    createViewState: (...args: unknown[]): unknown =>
      mockCreateViewState(...args),
  }),
  { virtual: true }
);

const ACCESSION = "GCF_009858895.2";

const CONFIG = {
  assembly: { name: ACCESSION },
  defaultTrackIds: ["rc-new-alignments", "rc-new-coverage"],
  tracks: [{ trackId: "rc-new-alignments" }, { trackId: "rc-new-coverage" }],
} as unknown as JBrowseConfig;

/**
 * A fake view state.
 * @param regions - What the assembly's regions resolve to.
 * @returns The state.
 */
function fakeState(regions: unknown = [{ refName: "NC_045512.2" }]): FakeState {
  return {
    session: {
      assemblyManager: {
        waitForAssembly: jest.fn().mockResolvedValue({ regions }),
      },
      view: {
        navToLocString: jest.fn().mockResolvedValue(undefined),
        showTrack: jest.fn(),
      },
    },
  };
}

/**
 * The fake state as openFirstSequence's parameter.
 * @param state - The fake state.
 * @returns The same object, typed as JBrowse's view state.
 */
function asViewState(
  state: FakeState
): Parameters<typeof openFirstSequence>[0] {
  return state as unknown as Parameters<typeof openFirstSequence>[0];
}

beforeEach(() => {
  mockCreateViewState.mockReset();
  mockShown.length = 0;
});

describe("JBrowseView", () => {
  it("builds its state from the config and shows every track on it", async () => {
    const state = fakeState();
    mockCreateViewState.mockReturnValue(state);
    render(<JBrowseView config={CONFIG} />);
    expect(mockCreateViewState).toHaveBeenCalledWith({
      assembly: CONFIG.assembly,
      tracks: CONFIG.tracks,
    });
    expect(mockShown.at(-1)).toBe(state);
    expect(state.session.view.showTrack.mock.calls).toEqual([
      ["rc-new-alignments"],
      ["rc-new-coverage"],
    ]);
    await waitFor(() =>
      expect(state.session.view.navToLocString).toHaveBeenCalledWith(
        "NC_045512.2",
        ACCESSION
      )
    );
  });

  it("shows each track once on the state it hands JBrowse, under StrictMode", () => {
    mockCreateViewState.mockImplementation(() => fakeState());
    render(
      <StrictMode>
        <JBrowseView config={CONFIG} />
      </StrictMode>
    );
    const shown = mockShown.at(-1) as FakeState;
    expect(shown.session.view.showTrack).toHaveBeenCalledTimes(2);
  });

  it("shows only defaultTrackIds when specified, while registering every track", () => {
    const state = fakeState();
    mockCreateViewState.mockReturnValue(state);
    const configWithDefaults = {
      ...CONFIG,
      defaultTrackIds: ["rc-new-alignments"],
    };
    render(<JBrowseView config={configWithDefaults} />);
    expect(mockCreateViewState).toHaveBeenCalledWith({
      assembly: configWithDefaults.assembly,
      tracks: configWithDefaults.tracks,
    });
    expect(state.session.view.showTrack.mock.calls).toEqual([
      ["rc-new-alignments"],
    ]);
  });

  it("shows no tracks when defaultTrackIds is empty", () => {
    const state = fakeState();
    mockCreateViewState.mockReturnValue(state);
    render(<JBrowseView config={{ ...CONFIG, defaultTrackIds: [] }} />);
    expect(state.session.view.showTrack).not.toHaveBeenCalled();
  });
});

describe("openFirstSequence", () => {
  it("opens a short first sequence in full", async () => {
    const state = fakeState([
      { end: 30_000, refName: "chr1", start: 0 },
      { end: 20_000, refName: "chr2", start: 0 },
    ]);
    await openFirstSequence(asViewState(state), ACCESSION);
    expect(state.session.assemblyManager.waitForAssembly).toHaveBeenCalledWith(
      ACCESSION
    );
    expect(state.session.view.navToLocString).toHaveBeenCalledTimes(1);
    expect(state.session.view.navToLocString).toHaveBeenCalledWith(
      "chr1",
      ACCESSION
    );
  });

  it("caps the initial window at 250 kb on long sequences and opens exact-250 kb sequences in full", async () => {
    const longState = fakeState([
      { end: 2_267_781, refName: "chr1", start: 0 },
    ]);
    await openFirstSequence(asViewState(longState), ACCESSION);
    expect(longState.session.view.navToLocString).toHaveBeenCalledWith(
      "chr1:1..250000",
      ACCESSION
    );

    const boundaryState = fakeState([
      { end: 250_000, refName: "chr1", start: 0 },
    ]);
    await openFirstSequence(asViewState(boundaryState), ACCESSION);
    expect(boundaryState.session.view.navToLocString).toHaveBeenCalledWith(
      "chr1",
      ACCESSION
    );

    const offsetState = fakeState([
      { end: 500_000, refName: "chr1", start: 1_000 },
    ]);
    await openFirstSequence(asViewState(offsetState), ACCESSION);
    expect(offsetState.session.view.navToLocString).toHaveBeenCalledWith(
      "chr1:1001..251000",
      ACCESSION
    );
  });

  it("opens the full sequence name when the region omits coordinates", async () => {
    const state = fakeState([{ refName: "chr1" }]);
    await openFirstSequence(asViewState(state), ACCESSION);
    expect(state.session.view.navToLocString).toHaveBeenCalledWith(
      "chr1",
      ACCESSION
    );
  });

  it("leaves the view alone when the assembly has no sequences", async () => {
    const state = fakeState([]);
    await openFirstSequence(asViewState(state), ACCESSION);
    expect(state.session.view.navToLocString).not.toHaveBeenCalled();
  });

  it("warns, rather than throwing, when the assembly can't be read", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    try {
      const state = fakeState();
      const error = new Error("no 2bit");
      state.session.assemblyManager.waitForAssembly.mockRejectedValue(error);
      await openFirstSequence(asViewState(state), ACCESSION);
      expect(state.session.view.navToLocString).not.toHaveBeenCalled();
      expect(warn).toHaveBeenCalledWith(
        `Couldn't open ${ACCESSION} in the genome browser`,
        error
      );
    } finally {
      warn.mockRestore();
    }
  });

  it("warns when JBrowse can't open the sequence", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    try {
      const state = fakeState();
      const error = new Error("bad region");
      state.session.view.navToLocString.mockRejectedValue(error);
      await openFirstSequence(asViewState(state), ACCESSION);
      expect(warn).toHaveBeenCalledWith(
        `Couldn't open ${ACCESSION} in the genome browser`,
        error
      );
    } finally {
      warn.mockRestore();
    }
  });
});
