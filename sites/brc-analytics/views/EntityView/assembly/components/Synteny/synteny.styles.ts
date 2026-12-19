import styled from "@emotion/styled";

// Keeps the section's height while a new comparison loads.
export const HeldBox = styled.div`
  min-width: 0;
`;

// The comparison's views, spaced as the section spaces its own children.
export const ComparisonBox = styled.div`
  display: grid;
  gap: 16px;
  min-width: 0;
`;
