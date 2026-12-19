import { ROUTES as SITE_ROUTES } from "@brc/routes/constants";
import { Link } from "@mui/material";
import { SectionHero } from "@repo/shared/components/layout/SectionHero/sectionHero";
import { LoganSearch } from "@repo/shared/components/LoganSearch/loganSearch";
import NextLink from "next/link";
import { useRouter } from "next/router";
import { Fragment, type JSX } from "react";
import { GeneLoganSearch } from "./components/GeneLoganSearch/geneLoganSearch";
import { LOGAN_ROUTES } from "./constants";
import { SearchContainer, SearchSection } from "./loganSearchView.styles";
import { getGeneUid } from "./utils";

const BREADCRUMBS = [
  { path: "/", text: "Home" },
  { path: SITE_ROUTES.LOGAN_SEARCH, text: "Logan Search" },
];

export const LoganSearchView = (): JSX.Element => {
  // On a direct load the query is empty until the router is ready, so a link to
  // a gene shows the usual form for a moment, then GeneLoganSearch replaces it.
  const geneUid = getGeneUid(useRouter().query);
  return (
    <Fragment>
      <SectionHero
        breadcrumbs={BREADCRUMBS}
        head="Logan Search"
        subHead={
          <Fragment>
            Search a DNA sequence against assembled contigs from the entire
            Sequence Read Archive, and get back the SRA accessions it occurs in.{" "}
            <Link component={NextLink} href={SITE_ROUTES.LOGAN_SEARCH_LEARN}>
              How it works
            </Link>
          </Fragment>
        }
      />
      <SearchSection>
        <SearchContainer>
          {geneUid ? (
            <GeneLoganSearch geneUid={geneUid} key={geneUid} />
          ) : (
            <LoganSearch routes={LOGAN_ROUTES} />
          )}
        </SearchContainer>
      </SearchSection>
    </Fragment>
  );
};
