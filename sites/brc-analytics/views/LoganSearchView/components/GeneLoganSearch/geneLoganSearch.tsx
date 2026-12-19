import {
  GENE_INDEXES,
  LOGAN_ROUTES,
} from "@brc/views/LoganSearchView/constants";
import { Alert, Link, Typography } from "@mui/material";
import { LoganSearch } from "@repo/shared/components/LoganSearch/loganSearch";
import { useGene } from "@repo/shared/hooks/useGene";
import { ROUTES } from "@repo/shared/routes/constants";
import { geneLabel, geneTitle } from "@repo/shared/services/genes/label";
import { formatNumber } from "@repo/shared/viewModelBuilders/viewModelBuilders";
import NextLink from "next/link";
import { type JSX } from "react";
import { type GeneLoganSearchProps } from "./types";

/**
 * Logan Search for a gene's longest coding sequence, ready to send. The backend
 * looks the sequence up, so the form names the gene and has no box to paste in.
 * @param props - Component props.
 * @param props.geneUid - The gene's UID.
 * @returns The search.
 */
export const GeneLoganSearch = ({
  geneUid,
}: GeneLoganSearchProps): JSX.Element => {
  const result = useGene(geneUid);
  if (result.status === "loading")
    return <Typography>Loading the gene…</Typography>;
  const ownSequenceLink = (
    <Link component={NextLink} href={LOGAN_ROUTES.searchPath}>
      Paste your own sequence instead
    </Link>
  );
  if (result.status !== "found")
    return (
      <Alert severity="warning">
        The gene couldn&apos;t be loaded. {ownSequenceLink}.
      </Alert>
    );
  const { gene } = result;
  if (gene.codingDnaBases === null)
    return (
      <Alert severity="info">
        {geneTitle(gene)} has no coding sequence to search for.{" "}
        {ownSequenceLink}.
      </Alert>
    );
  return (
    <LoganSearch
      gene={{
        indexes: GENE_INDEXES,
        name: geneLabel(gene),
        summary: (
          <div>
            <Typography>
              <Link
                component={NextLink}
                href={`${ROUTES.GENE_DETAIL}?uid=${geneUid}`}
              >
                {geneTitle(gene)}
              </Link>
              , {gene.organism.name}
            </Typography>
            <Typography color="textSecondary" variant="body2">
              The gene&apos;s longest coding sequence,{" "}
              {formatNumber(gene.codingDnaBases)} bases. {ownSequenceLink}.
            </Typography>
          </div>
        ),
        uid: geneUid,
      }}
      routes={LOGAN_ROUTES}
    />
  );
};
