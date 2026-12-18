import { formatConfidence } from "@brc/views/GeneDetailView/components/BionymSection/utils";
import { BIONYM_LABEL } from "@brc/views/GenesView/components/StarterGenes/constants";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { TableCell, TableRow, Typography } from "@mui/material";
import { useGeneBionym } from "@repo/shared/hooks/useGeneBionym";
import { ROUTES } from "@repo/shared/routes/constants";
import { EMPTY_VALUE } from "@repo/shared/services/genes/constants";
import Link from "next/link";
import { type JSX } from "react";
import { type StarterGeneRowProps } from "./types";

/**
 * A starter gene, linked to its page, with the statement of BioNym's summary
 * chosen for it and its confidence, once loaded.
 * @param props - Component props.
 * @param props.gene - The starter gene.
 * @returns The gene's table row.
 */
export const StarterGeneRow = ({ gene }: StarterGeneRowProps): JSX.Element => {
  const { bionymStatement, geneUid, locusTag, note, organism, symbol } = gene;
  const bionym = useGeneBionym(bionymStatement === null ? undefined : geneUid);
  const statement =
    bionymStatement === null ? undefined : bionym?.summary[bionymStatement];
  return (
    <TableRow>
      <TableCell>
        <Link href={`${ROUTES.GENE_DETAIL}?uid=${geneUid}`}>{locusTag}</Link>
      </TableCell>
      <TableCell>{symbol ?? EMPTY_VALUE}</TableCell>
      <TableCell>{organism}</TableCell>
      <TableCell>
        <Typography component="div" variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
          {note}
        </Typography>
        {statement && (
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            component="div"
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
          >
            {BIONYM_LABEL} {statement.text} (confidence{" "}
            {formatConfidence(statement.confidence)})
          </Typography>
        )}
      </TableCell>
    </TableRow>
  );
};
