import { SyntenyView } from "@brc/views/EntityView/assembly/components/Synteny/components/SyntenyView/syntenyView";
import {
  type Comparison,
  type SequencePair,
} from "@brc/views/EntityView/assembly/components/Synteny/types";
import { render } from "@testing-library/react";
import { type JSX, StrictMode } from "react";

const mockCreateViewStateAsync = jest.fn();
const mockUseCreateViewState = jest.fn();

// JBrowse exports only ESM, which Jest can't resolve, so the mock is
// virtual; the wrapper's own calls are what's under test.
jest.mock(
  "@jbrowse/react-app2",
  () => ({
    JBrowseApp: (): JSX.Element => <div data-testid="synteny-app" />,
    createViewStateAsync: (...args: unknown[]): unknown =>
      mockCreateViewStateAsync(...args),
    useCreateViewState: (...args: unknown[]): unknown =>
      mockUseCreateViewState(...args),
  }),
  { virtual: true }
);

const PVP01 = "GCA_900093555.2";
const SALI = "GCF_000002415.2";
const PAF_URL = "http://localhost:8080/api/datasets/ga/display?to_ext=paf";

const COMPARISON = {
  bundle: { bundle_id: "ga-pvp01-sali", producer: { id: "genome-alignment" } },
  other: { accession: SALI, name: "Salvador I" },
  paf: { role: "alignment", url: PAF_URL },
  self: { accession: PVP01, name: "PvP01" },
  side: "assembly",
} as unknown as Comparison;

/**
 * A JBrowse app session with only its dotplot, which records each linear
 * synteny view it's asked to add. It never opens one, so every showPair
 * call adds a view and the calls can be counted.
 * @returns The session.
 */
function fakeSession(): { addView: jest.Mock; views: { type: string }[] } {
  return { addView: jest.fn(), views: [{ type: "DotplotView" }] };
}

/**
 * Render the view under StrictMode, which runs each effect twice.
 * @param pair - The pair to show.
 * @returns A function that rerenders it with another pair.
 */
function renderView(
  pair: SequencePair | undefined
): (next: SequencePair | undefined) => void {
  const view = (p: SequencePair | undefined): JSX.Element => (
    <StrictMode>
      <SyntenyView comparison={COMPARISON} pafLocation="blob:x" pair={p} />
    </StrictMode>
  );
  const { rerender } = render(view(pair));
  return (next) => rerender(view(next));
}

let session: ReturnType<typeof fakeSession>;

beforeEach(() => {
  session = fakeSession();
  // The same app on every render, as the hook keeps it for the mount.
  const viewState = { session };
  mockCreateViewStateAsync.mockReset();
  mockUseCreateViewState.mockReset();
  mockUseCreateViewState.mockImplementation(() => viewState);
});

describe("SyntenyView", () => {
  it("builds the app from the comparison's config, reading the given PAF", async () => {
    const preloadSessionTypes = jest.fn().mockResolvedValue(undefined);
    mockCreateViewStateAsync.mockResolvedValue({
      pluginManager: { preloadSessionTypes },
    });
    renderView(undefined);
    const [create] = mockUseCreateViewState.mock.calls[0];
    await create();
    const [{ config }] = mockCreateViewStateAsync.mock.calls[0];
    expect(config.tracks[0].adapter.pafLocation.uri).toBe("blob:x");
    expect(config.defaultSession.views[0].type).toBe("DotplotView");
    expect(preloadSessionTypes).toHaveBeenCalledWith({
      views: [{ type: "LinearSyntenyView" }],
    });
  });

  it("keeps to the dotplot until there's a pair", () => {
    renderView(undefined);
    expect(session.addView).not.toHaveBeenCalled();
  });

  it("shows a pair once under StrictMode's double effects", () => {
    renderView({ other: "NC_009919.1", self: "LT635625.2" });
    expect(session.addView).toHaveBeenCalledTimes(1);
    const [type, { init }] = session.addView.mock.calls[0];
    expect(type).toBe("LinearSyntenyView");
    expect(init.views.map(({ loc }: { loc: string }) => loc)).toEqual([
      "LT635625.2",
      "NC_009919.1",
    ]);
  });

  it("shows each new pair once, and the same pair only once", () => {
    const first = { other: "NC_009919.1", self: "LT635625.2" };
    const rerender = renderView(first);
    rerender(first);
    expect(session.addView).toHaveBeenCalledTimes(1);
    rerender({ other: "NC_009918.1", self: "LT635624.2" });
    expect(session.addView).toHaveBeenCalledTimes(2);
    const [, { init }] = session.addView.mock.calls[1];
    expect(init.views.map(({ loc }: { loc: string }) => loc)).toEqual([
      "LT635624.2",
      "NC_009918.1",
    ]);
  });
});
