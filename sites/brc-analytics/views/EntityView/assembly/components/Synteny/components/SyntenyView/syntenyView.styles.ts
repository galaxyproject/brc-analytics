import styled from "@emotion/styled";

// JBrowse's app is laid out to fill the viewport. In a page section it should
// be as wide as the section and only as tall as its views. Its own classes
// are generated, so these rules go by structure: the app root, its main
// column and that column's menu bar and views, and the 300px spacer it
// leaves under the views for scrolling.
export const ViewerBox = styled.div`
  min-width: 0;

  .MuiScopedCssBaseline-root > div,
  .MuiScopedCssBaseline-root > div > div {
    height: auto;
    min-width: 0;
  }

  .MuiScopedCssBaseline-root > div > div > * {
    min-width: 0;
    overflow: hidden;
  }

  .MuiScopedCssBaseline-root > div > div > div > div > div:last-child:empty {
    display: none;
  }

  /* The linear synteny view puts its location boxes side by side in one
     span that doesn't wrap, wider than a phone; let the second drop below. */
  .MuiFormGroup-row > span {
    flex-wrap: wrap;
    max-width: 100%;
  }
`;
