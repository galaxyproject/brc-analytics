import { readFileSync } from "fs";
import { join } from "path";

// syntenyView.styles.ts sizes JBrowse's app through a CSS variable its
// sources read, since react-app2 has no prop for it. JBrowse can't load in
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
  it("is react-app2 5.0.0-beta.26", () => {
    const pkg = JSON.parse(jbrowseSource("react-app2/package.json"));
    expect(pkg.version).toBe("5.0.0-beta.26");
  });

  it("takes the app's height from --jbrowse-app-height", () => {
    const app = jbrowseSource("app-core/esm/ui/App/App.js");
    expect(app).toContain("height: 'var(--jbrowse-app-height, 100vh)'");
  });
});
