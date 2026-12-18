import {
  StyledInset,
  StyledTableGroup,
} from "@brc/views/GenesView/genesView.styles";
import { describeMatch, describeTotals } from "@brc/views/GenesView/utils";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from "@mui/material";
import { ROUTES } from "@repo/shared/routes/constants";
import {
  EMPTY_VALUE,
  GENE_SEARCH_LIMIT,
  GENE_SEARCH_MAX_LENGTH,
  GENE_SEARCH_MAX_WORDS,
} from "@repo/shared/services/genes/constants";
import { geneLabel, geneSymbol } from "@repo/shared/services/genes/label";
import Link from "next/link";
import { type JSX, type ReactNode } from "react";
import { type GeneSearchResultsProps } from "./types";

/**
 * A gene search's results, each with what it matched on, after how many
 * genes in how many assemblies matched; or why there are none.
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
  const { assemblyCount, results, total, truncated } = search;
  if (results.length === 0)
    return (
      <Message>
        No genes match &ldquo;{query}&rdquo;
        {limit && ` in ${limit.name}`}.
      </Message>
    );
  return (
    <StyledTableGroup>
      <Message>
        {describeTotals(total, assemblyCount, limit)}
        {truncated &&
          ` Showing the first ${GENE_SEARCH_LIMIT}; refine your search${limit ? "" : ", or limit it to a genus or species"}.`}
      </Message>
      <TableContainer>
        <Table>
          <TableHead>
            <TableRow>
              <TableCell>Gene ID</TableCell>
              <TableCell>Symbol</TableCell>
              <TableCell>Organism</TableCell>
              <TableCell>Match</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {results.map((result) => (
              <TableRow key={result.geneUid}>
                <TableCell>
                  <Link href={`${ROUTES.GENE_DETAIL}?uid=${result.geneUid}`}>
                    {geneLabel(result)}
                  </Link>
                </TableCell>
                <TableCell>{geneSymbol(result) ?? EMPTY_VALUE}</TableCell>
                <TableCell>{result.organism.name}</TableCell>
                <TableCell>{describeMatch(result.matchedOn)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
    </StyledTableGroup>
  );
};

/**
 * A line of text about the search.
 * @param props - Component props.
 * @param props.children - The text.
 * @returns The text, announced to screen readers when it changes.
 */
const Message = ({ children }: { children: ReactNode }): JSX.Element => (
  <StyledInset>
    <Typography role="status" variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
      {children}
    </Typography>
  </StyledInset>
);
