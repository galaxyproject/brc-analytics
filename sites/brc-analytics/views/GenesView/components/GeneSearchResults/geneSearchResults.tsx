import { Message } from "@brc/views/GenesView/components/Message/message";
import { describeTotals } from "@brc/views/GenesView/utils";
import { Stack } from "@mui/material";
import {
  GENE_SEARCH_LIMIT,
  GENE_SEARCH_MAX_LENGTH,
  GENE_SEARCH_MAX_WORDS,
} from "@repo/shared/services/genes/constants";
import { type JSX } from "react";
import { GeneResultsTable } from "./components/GeneResultsTable/geneResultsTable";
import { StyledGridPaper } from "./geneSearchResults.styles";
import { type GeneSearchResultsProps } from "./types";

/**
 * A gene search's results, after how many genes in how many assemblies
 * matched; or why there are none. Each result shows the gene's ID, symbol,
 * protein name and organism, with the searched words marked, and beneath the
 * ID what else it matched on when no column shows it.
 * @param props - Component props.
 * @param props.limit - The genus or species the search is limited to.
 * @param props.query - The search, as typed.
 * @param props.search - The search's state.
 * @returns The results' count and table, or a message.
 */
export const GeneSearchResults = ({
  limit,
  query,
  search,
}: GeneSearchResultsProps): JSX.Element => {
  switch (search.status) {
    case "loading":
      return <Message>Searching…</Message>;
    case "unavailable":
      return (
        <Message>
          Gene search is unavailable right now. Please try again later.
        </Message>
      );
    case "invalid":
      return (
        <Message>
          Search for at most {GENE_SEARCH_MAX_WORDS} words and{" "}
          {GENE_SEARCH_MAX_LENGTH} characters.
        </Message>
      );
  }
  const { assemblyCount, results, searched, total, truncated } = search;
  if (results.length === 0)
    return (
      <Message>
        No genes match &ldquo;{query}&rdquo;
        {limit && ` in ${limit.name}`}.
      </Message>
    );
  return (
    <Stack spacing={4} useFlexGap>
      <Message>
        {describeTotals(total, assemblyCount, limit)}
        {truncated &&
          ` Showing the first ${GENE_SEARCH_LIMIT}; refine your search${limit ? "" : ", or limit it to a genus or species"}.`}
      </Message>
      <StyledGridPaper>
        <GeneResultsTable results={results} searched={searched} />
      </StyledGridPaper>
    </Stack>
  );
};
