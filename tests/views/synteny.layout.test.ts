import { readFileSync } from "fs";
import { join } from "path";

// syntenyView.styles.ts sizes JBrowse's app by the elements these sources
// render, since react-app2 has no setting for it. JBrowse can't load in
// Jest, so this reads them instead: when an upgrade changes one, check the
// styles against the new layout and update both.

/**
 * A file of an installed JBrowse package's ESM build.
 * @param path - The path under node_modules/@jbrowse.
 * @returns The file's source.
 */
function jbrowseSource(path: string): string {
  return readFileSync(
    join(__dirname, "..", "..", "node_modules", "@jbrowse", path),
    "utf8"
  );
}

describe("the JBrowse layout the synteny view's styles assume", () => {
  it("is react-app2 4.3.0, whose app takes nothing but its view state", () => {
    const pkg = JSON.parse(jbrowseSource("react-app2/package.json"));
    expect(pkg.version).toBe("4.3.0");
    const app = jbrowseSource("react-app2/esm/JBrowseApp/JBrowseApp.js");
    expect(app).toContain("function JBrowseApp({ viewState, })");
    // The app is the only child of the scoped baseline.
    expect(app).toContain(
      "_jsx(ScopedCssBaseline, { children: _jsx(Suspense, { fallback: _jsx(LoadingEllipses, {}), children: _jsx(App,"
    );
  });

  it("fills the viewport from the app's root and its main column", () => {
    const app = jbrowseSource("app-core/esm/ui/App/App.js");
    expect(app.match(/height: '100vh'/g)).toHaveLength(2);
    // The main column, a child of the root, starts with the menu bar.
    expect(app).toContain(
      '_jsxs("div", { className: classes.appContainer, children: [_jsx(AppBar,'
    );
  });

  it("leaves an empty spacer after the views", () => {
    const views = jbrowseSource("app-core/esm/ui/App/ClassicViewsContainer.js");
    expect(views).toMatch(/spacer: \{\s+height: 300,\s+\}/);
    expect(views).toContain(
      'views.map(view => (_jsx(ViewContainer, { view: view, session: session }, view.id))), _jsx("div", { className: classes.spacer })'
    );
    const view = jbrowseSource("app-core/esm/ui/App/ViewContainer.js");
    expect(view).toContain('"data-testid": `view-container-${view.id}`');
  });

  it("labels each location box with a p after it, 10px away", () => {
    const boxes = jbrowseSource(
      "plugin-linear-comparative-view/esm/LinearComparativeView/components/HeaderSearchBoxes.js"
    );
    expect(boxes).toMatch(
      /bp: \{\s+display: 'flex',\s+alignItems: 'center',\s+marginLeft: 10,\s+\}/
    );
    expect(boxes).toContain(
      '_jsx(SearchBox, { model: view, showHelp: false }), _jsxs(Typography, { variant: "body2", color: "textSecondary", className: classes.bp,'
    );
  });

  it("puts a linear synteny view's location boxes in one span", () => {
    const header = jbrowseSource(
      "plugin-linear-comparative-view/esm/LinearComparativeView/components/Header.js"
    );
    expect(header).toContain("_jsxs(FormGroup, { row: true,");
    expect(header).toContain(
      'showSearchBoxes ? (_jsx("span", { className: sideBySide ? classes.inline : undefined'
    );
  });
});
