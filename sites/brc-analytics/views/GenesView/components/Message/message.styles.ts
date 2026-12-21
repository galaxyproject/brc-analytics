import { bpDownSm } from "@databiosphere/findable-ui/lib/styles/common/mixins/breakpoints";
import styled from "@emotion/styled";

// Text inset from the card's edges, which the results table reaches, as the
// card's own text is inset.
export const StyledInset = styled("div")`
  padding: 0 20px;

  ${bpDownSm} {
    padding: 0 16px;
  }
`;
