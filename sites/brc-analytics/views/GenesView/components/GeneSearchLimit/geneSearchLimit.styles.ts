import { StyledAutocomplete as SearchAllFiltersAutocomplete } from "@databiosphere/findable-ui/lib/components/Filter/components/SearchAllFilters/searchAllFilters.styles";
import styled from "@emotion/styled";
import { type Autocomplete } from "@mui/material";

// findable-ui's SearchAllFilters field, sized to sit beside the search box.
export const StyledAutocomplete = styled(SearchAllFiltersAutocomplete)`
  &.MuiAutocomplete-root {
    flex: 1 1 240px;
  }
` as typeof Autocomplete;
