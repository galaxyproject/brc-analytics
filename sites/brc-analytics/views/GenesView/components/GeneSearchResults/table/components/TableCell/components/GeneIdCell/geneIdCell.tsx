import { COLUMN_ID } from "@brc/views/GenesView/components/GeneSearchResults/table/constants";
import { getPartialCellContext } from "@brc/views/GenesView/components/GeneSearchResults/table/utils";
import { getOtherMatch } from "@brc/views/GenesView/components/GeneSearchResults/utils";
import { RankedCell } from "@databiosphere/findable-ui/lib/components/Table/components/TableCell/components/RankedCell/rankedCell";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Typography } from "@mui/material";
import { ROUTES } from "@repo/shared/routes/constants";
import { type GeneSearchResult } from "@repo/shared/services/genes/types";
import { type CellContext } from "@tanstack/react-table";
import Link from "next/link";
import { type JSX } from "react";
import { StyledGeneId } from "./geneIdCell.styles";

/**
 * A result's gene ID, linked to its page, with the searched words marked;
 * beneath it, what the gene matched on when no column shows it, such as an
 * NCBI Gene ID.
 * @param cellContext - Cell context.
 * @returns The gene ID cell.
 */
export const GeneIdCell = (
  cellContext: CellContext<GeneSearchResult, string>
): JSX.Element => {
  const { row, table } = cellContext;
  const otherMatch = getOtherMatch(row.original);
  return (
    <StyledGeneId>
      <Link href={`${ROUTES.GENE_DETAIL}?uid=${row.original.geneUid}`}>
        <RankedCell {...cellContext} />
      </Link>
      {otherMatch && (
        <Typography
          color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
          variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
        >
          {otherMatch.label}{" "}
          <RankedCell
            {...getPartialCellContext<GeneSearchResult, string>(
              otherMatch.value,
              COLUMN_ID.OTHER_MATCH
            )}
            row={row}
            table={table}
          />
        </Typography>
      )}
    </StyledGeneId>
  );
};
