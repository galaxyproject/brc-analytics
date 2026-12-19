import {
  BackPageContent,
  BackPageContentSingleColumn,
  BackPageHero,
} from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/backPageView.styles";
import { STACK_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/stack";
import { BetaChip } from "@repo/shared/components/BetaChip/betaChip";
import { type JSX } from "react";
import { GeneBetaNotice } from "./components/GeneBetaNotice/geneBetaNotice";
import { GeneDataSummary } from "./components/GeneDataSummary/geneDataSummary";
import { GeneSearchForm } from "./components/GeneSearchForm/geneSearchForm";
import { GeneSearchResults } from "./components/GeneSearchResults/geneSearchResults";
import { StarterGenes } from "./components/StarterGenes/starterGenes";
import {
  StyledBackPageView,
  StyledFluidPaper,
  StyledInset,
  StyledStack,
  StyledTitle,
} from "./genesView.styles";
import { type GenesViewProps } from "./types";

/**
 * The genes page, a beta: what the gene data covers, a search box with a
 * genus or species limit, and the search's results, or genes to start with
 * until a search is made. Submitting the search already shown starts no new
 * search, so it adds no history entry; if that search failed, it is retried.
 * @param props - Component props.
 * @param props.coverage - The gene data's coverage; null until it loads.
 * @param props.limit - The genus or species the search is limited to, from
 * the page's ?genus= or ?species=.
 * @param props.onLimit - Called with a new limit; null to remove it.
 * @param props.onSearch - Called with a new search; empty to clear it.
 * @param props.query - The search shown, from the page's ?q=.
 * @param props.search - The search's state.
 * @returns The genes page.
 */
export const GenesView = ({
  coverage,
  limit,
  onLimit,
  onSearch,
  query,
  search,
}: GenesViewProps): JSX.Element => {
  const onSubmit = (q: string): void => {
    if (q !== query) onSearch(q);
    else if (search.status === "unavailable") search.retry();
  };
  return (
    <StyledBackPageView>
      <BackPageHero>
        <StyledStack
          direction={STACK_PROPS.DIRECTION.ROW}
          spacing={2}
          useFlexGap
        >
          <StyledTitle>Genes</StyledTitle>
          <BetaChip />
        </StyledStack>
        <GeneDataSummary coverage={coverage} />
      </BackPageHero>
      <BackPageContent>
        <BackPageContentSingleColumn>
          <GeneBetaNotice />
          <StyledFluidPaper elevation={0}>
            <StyledInset>
              <GeneSearchForm
                coverage={coverage}
                limit={limit}
                onLimit={onLimit}
                onSearch={onSubmit}
                query={query}
              />
            </StyledInset>
            {search.status === "idle" ? (
              <StarterGenes />
            ) : (
              <GeneSearchResults limit={limit} query={query} search={search} />
            )}
          </StyledFluidPaper>
        </BackPageContentSingleColumn>
      </BackPageContent>
    </StyledBackPageView>
  );
};
