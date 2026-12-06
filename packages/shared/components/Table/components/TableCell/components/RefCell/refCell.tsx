import { STATUS_CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/constants";
import { StatusChip } from "@databiosphere/findable-ui/lib/contracts/cc/StatusChip/statusChip";
import { type CellContext } from "@tanstack/react-table";
import { type JSX } from "react";

interface BaseRowData {
  isRef: boolean;
}

export const RefCell = <TData extends BaseRowData = BaseRowData>({
  row,
}: CellContext<TData, unknown>): JSX.Element => {
  const {
    original: { isRef },
  } = row;
  return (
    <StatusChip
      color={
        isRef
          ? STATUS_CHIP_PROPS.COLOR.SUCCESS
          : STATUS_CHIP_PROPS.COLOR.DEFAULT
      }
      label={isRef ? "Yes" : "No"}
    />
  );
};
