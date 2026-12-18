import { GeneSearchLimit } from "@brc/views/GenesView/components/GeneSearchLimit/geneSearchLimit";
import { describeLimit } from "@brc/views/GenesView/utils";
import { FilterTag } from "@databiosphere/findable-ui/lib/components/Filter/components/FilterTag/filterTag";
import { Button, TextField } from "@mui/material";
import { GENE_SEARCH_MAX_LENGTH } from "@repo/shared/services/genes/constants";
import { type FormEvent, type JSX, useState } from "react";
import {
  StyledForm,
  StyledLimits,
  StyledSearch,
} from "./geneSearchForm.styles";
import { type GeneSearchFormProps } from "./types";

/**
 * A text box that searches genes when submitted, beside a box that limits the
 * search to a genus or species, whose choice shows beneath as a tag that
 * removes it. A new query (as on going Back) resets what the text box shows;
 * the form stays mounted, so the box or button that submitted keeps focus.
 * @param props - Component props.
 * @param props.coverage - The gene data's coverage, for the limit box.
 * @param props.limit - The genus or species the search is limited to.
 * @param props.onLimit - Called with a new limit; null to remove it.
 * @param props.onSearch - Called with the text when the form is submitted.
 * @param props.query - The search being shown.
 * @returns The form, and the limit's tag.
 */
export const GeneSearchForm = ({
  coverage,
  limit,
  onLimit,
  onSearch,
  query,
}: GeneSearchFormProps): JSX.Element => {
  const [value, setValue] = useState(query);
  // The query value was last reset to, so a new one resets it during render
  // rather than after it.
  const [shownQuery, setShownQuery] = useState(query);
  if (query !== shownQuery) {
    setShownQuery(query);
    setValue(query);
  }
  const onSubmit = (event: FormEvent): void => {
    event.preventDefault();
    onSearch(value.trim());
  };
  return (
    <StyledSearch>
      <StyledForm onSubmit={onSubmit} role="search">
        <TextField
          fullWidth
          label="Search genes"
          onChange={(event): void => setValue(event.target.value)}
          placeholder="A gene ID, symbol, accession or product word, e.g. AMA1"
          size="small"
          slotProps={{ htmlInput: { maxLength: GENE_SEARCH_MAX_LENGTH } }}
          type="search"
          value={value}
        />
        <GeneSearchLimit coverage={coverage} onLimit={onLimit} />
        <Button type="submit" variant="contained">
          Search
        </Button>
      </StyledForm>
      {limit && (
        <StyledLimits>
          <FilterTag
            label={describeLimit(limit)}
            onRemove={(): void => onLimit(null)}
          />
        </StyledLimits>
      )}
    </StyledSearch>
  );
};
