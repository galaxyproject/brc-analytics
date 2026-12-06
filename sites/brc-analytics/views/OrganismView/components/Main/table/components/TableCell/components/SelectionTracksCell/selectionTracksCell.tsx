import type { PangenomeMember } from "@brc/apis/pangenome";
import { STATUS_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/constants";
import { StatusChip } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/statusChip";
import { type CellContext } from "@tanstack/react-table";
import { type JSX } from "react";

/**
 * Selection tracks cell for the pangenome members table: a chip indicating
 * whether the member has selection tracks.
 * @param props - Component props.
 * @param props.row - Row context.
 * @returns The selection tracks cell.
 */
export const SelectionTracksCell = ({
  row,
}: CellContext<PangenomeMember, unknown>): JSX.Element => {
  const {
    original: { hasSelectionTracks },
  } = row;
  return (
    <StatusChip
      color={
        hasSelectionTracks
          ? STATUS_CHIP_PROPS.COLOR.SUCCESS
          : STATUS_CHIP_PROPS.COLOR.DEFAULT
      }
      label={hasSelectionTracks ? "Yes" : "No"}
    />
  );
};
