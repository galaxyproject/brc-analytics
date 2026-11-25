import styled from "@emotion/styled";

// react-app2 4.3.0 has no prop, config or theme setting for its size, and
// fills the viewport: @jbrowse/app-core's ui/App/App.js gives its root grid
// and the main column holding the menu bar and views height 100vh, and
// ui/App/ClassicViewsContainer.js leaves an empty 300px spacer after the
// views. In a page section it should be as wide as the section and as tall
// as its views. JBrowse's own classes are generated, so these rules hang on
// the MUI classes and test ids it renders; tests/views/synteny.layout.test.ts
// fails if those sources stop saying what the rules assume.
export const ViewerBox = styled.div`
  min-width: 0;

  /* App's root grid, and its main column: the one holding the menu bar. */
  .MuiScopedCssBaseline-root > div,
  .MuiScopedCssBaseline-root > div > div:has(> .MuiAppBar-root) {
    height: auto;
    min-width: 0;
  }

  /* The menu bar and views, which would otherwise widen the grid's 1fr
     column to fit their content. */
  .MuiScopedCssBaseline-root > div > div:has(> .MuiAppBar-root) > * {
    min-width: 0;
    overflow: hidden;
  }

  /* The spacer after the views. */
  [data-testid^="view-container-"] ~ div:empty {
    display: none;
  }

  /* The linear synteny view puts its location boxes side by side in one
     span that doesn't wrap, wider than a phone; let the second drop below. */
  .MuiFormGroup-row > span {
    flex-wrap: wrap;
    max-width: 100%;
  }

  /* Each location box's assembly label is the last p in its span, and the
     site's global baseline zeroes a last-child p's margin, outranking
     JBrowse's single-class rule; without its 10px gap the box covers the
     label's first letter. */
  .MuiAutocomplete-root + p:last-child {
    margin-left: 10px;
  }
`;
