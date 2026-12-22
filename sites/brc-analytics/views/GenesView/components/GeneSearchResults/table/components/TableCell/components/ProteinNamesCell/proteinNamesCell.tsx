import { COLUMN_ID } from "@brc/views/GenesView/components/GeneSearchResults/table/constants";
import {
  getPartialCellContext,
  matchedFirst,
} from "@brc/views/GenesView/components/GeneSearchResults/table/utils";
import { RankedCell } from "@databiosphere/findable-ui/lib/components/Table/components/TableCell/components/RankedCell/rankedCell";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Stack, Typography } from "@mui/material";
import { EMPTY_VALUE } from "@repo/shared/services/genes/constants";
import { shownProteinNames } from "@repo/shared/services/genes/label";
import { type GeneSearchResult } from "@repo/shared/services/genes/types";
import { type CellContext } from "@tanstack/react-table";
import { type JSX } from "react";

/**
 * A result's protein names, one per line, with the searched words marked:
 * the first few, the one the search matched and those holding a searched
 * word first, then how many more.
 * @param cellContext - Cell context.
 * @param cellContext.row - Row.
 * @param cellContext.table - Table.
 * @returns The names, or EMPTY_VALUE for none.
 */
export const ProteinNamesCell = ({
  row,
  table,
}: CellContext<GeneSearchResult, string>): JSX.Element | string => {
  const { matchedOn, proteinNames } = row.original;
  if (proteinNames.length === 0) return EMPTY_VALUE;
  const { more, shown } = shownProteinNames(
    matchedFirst(proteinNames, matchedOn.value, table.getState().globalFilter)
  );
  return (
    <Stack spacing={1} useFlexGap>
      {shown.map((name) => (
        <div key={name}>
          <RankedCell
            {...getPartialCellContext<GeneSearchResult, string>(
              name,
              COLUMN_ID.PROTEIN_NAMES
            )}
            row={row}
            table={table}
          />
        </div>
      ))}
      {more > 0 && (
        <Typography
          color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
          variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
        >
          and {more} more
        </Typography>
      )}
    </Stack>
  );
};
