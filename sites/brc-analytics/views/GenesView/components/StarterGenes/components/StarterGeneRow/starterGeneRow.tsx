import { BIONYM_TAG } from "@brc/views/GenesView/components/StarterGenes/constants";
import { STATUS_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/constants";
import { StatusChip } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/statusChip";
import { STACK_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/stack";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Stack, TableCell, TableRow, Typography } from "@mui/material";
import { ROUTES } from "@repo/shared/routes/constants";
import { EMPTY_VALUE } from "@repo/shared/services/genes/constants";
import Link from "next/link";
import { type JSX } from "react";
import { type StarterGeneRowProps } from "./types";

/**
 * A starter gene, linked to its page, with a BioNym tag if BioNym has
 * summarized it, as the pangenome table tags its anchor assembly.
 * @param props - Component props.
 * @param props.gene - The starter gene.
 * @returns The gene's table row.
 */
export const StarterGeneRow = ({ gene }: StarterGeneRowProps): JSX.Element => {
  const { bionym, geneUid, locusTag, note, organism, symbol } = gene;
  return (
    <TableRow>
      <TableCell>
        <Link href={`${ROUTES.GENE_DETAIL}?uid=${geneUid}`}>{locusTag}</Link>
      </TableCell>
      <TableCell>{symbol ?? EMPTY_VALUE}</TableCell>
      <TableCell>{organism}</TableCell>
      <TableCell>
        <Stack direction={STACK_PROPS.DIRECTION.ROW} spacing={2} useFlexGap>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
            {note}
          </Typography>
          {bionym && (
            <StatusChip
              color={STATUS_CHIP_PROPS.COLOR.INFO}
              label={BIONYM_TAG}
            />
          )}
        </Stack>
      </TableCell>
    </TableRow>
  );
};
