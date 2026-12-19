import type { PangenomeMember } from "@brc/apis/pangenome";
import { STATUS_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/constants";
import { StatusChip } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/statusChip";
import { STACK_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/stack";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Stack, Typography } from "@mui/material";
import { type CellContext } from "@tanstack/react-table";
import { type JSX } from "react";

/**
 * Assembly cell for the pangenome members table: the member name, an optional
 * "Anchor" chip on the reference anchor, then the accession — matching the
 * assemblies-table cell layout.
 * @param props - Component props.
 * @param props.row - Row context.
 * @returns The assembly cell.
 */
export const AssemblyCell = ({
  row,
}: CellContext<PangenomeMember, unknown>): JSX.Element => {
  const { original } = row;
  const { accession, isAnchor, name } = original;
  return (
    <Stack spacing={2} useFlexGap>
      <Stack direction={STACK_PROPS.DIRECTION.ROW} spacing={2} useFlexGap>
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
          {name}
        </Typography>
        {isAnchor && (
          <StatusChip color={STATUS_CHIP_PROPS.COLOR.INFO} label="Anchor" />
        )}
      </Stack>
      <Typography
        color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
        variant={TYPOGRAPHY_PROPS.VARIANT.BODY_SMALL_400}
      >
        {accession}
      </Typography>
    </Stack>
  );
};
