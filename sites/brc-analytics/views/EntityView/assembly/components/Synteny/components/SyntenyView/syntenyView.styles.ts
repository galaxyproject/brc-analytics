import styled from "@emotion/styled";

// JBrowse's app is as tall as the viewport unless its embedder sets
// --jbrowse-app-height (@jbrowse/app-core's ui/App/App.js). In a page section
// it should be as tall as its views, so the height is left to its content.
// tests/views/synteny.layout.test.ts fails if JBrowse stops reading the
// variable.
export const ViewerBox = styled.div`
  --jbrowse-app-height: auto;
  min-width: 0;
`;
