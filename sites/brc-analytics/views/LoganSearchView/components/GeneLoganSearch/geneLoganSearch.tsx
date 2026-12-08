import { LOGAN_ROUTES } from "@brc/views/LoganSearchView/constants";
import { getGeneSearch } from "@brc/views/LoganSearchView/utils";
import { Alert, Link, Typography } from "@mui/material";
import { LoganSearch } from "@repo/shared/components/LoganSearch/loganSearch";
import { useGeneCodingDna } from "@repo/shared/hooks/useGeneCodingDna";
import { ROUTES } from "@repo/shared/routes/constants";
import { geneTitle } from "@repo/shared/services/genes/label";
import NextLink from "next/link";
import { Fragment, type JSX } from "react";
import { type GeneLoganSearchProps } from "./types";

/**
 * Logan Search with a gene's coding DNA filled in, ready to send. If the DNA
 * can't be loaded, it says so above the usual form.
 * @param props - Component props.
 * @param props.geneUid - The gene's UID.
 * @returns The search.
 */
export const GeneLoganSearch = ({
  geneUid,
}: GeneLoganSearchProps): JSX.Element => {
  const result = useGeneCodingDna(geneUid);
  if (result.status === "loading")
    return <Typography>Loading the gene&apos;s DNA…</Typography>;
  if (result.status === "unavailable")
    return (
      <Fragment>
        <Alert severity="warning">
          The gene&apos;s DNA couldn&apos;t be loaded. You can paste a sequence
          below instead.
        </Alert>
        <LoganSearch routes={LOGAN_ROUTES} />
      </Fragment>
    );
  const { codingDna, gene } = result;
  return (
    <Fragment>
      <Typography>
        Filled in with the coding DNA of{" "}
        <Link
          component={NextLink}
          href={`${ROUTES.GENE_DETAIL}?uid=${geneUid}`}
        >
          {geneTitle(gene)}
        </Link>
        , {gene.organism.name}.
      </Typography>
      <LoganSearch
        initial={getGeneSearch(gene, codingDna)}
        routes={LOGAN_ROUTES}
      />
    </Fragment>
  );
};
