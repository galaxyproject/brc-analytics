import { RankedCell } from "@databiosphere/findable-ui/lib/components/Table/components/TableCell/components/RankedCell/rankedCell";
import { EMPTY_VALUE } from "@repo/shared/services/genes/constants";
import { type GeneSearchResult } from "@repo/shared/services/genes/types";
import { type CellContext } from "@tanstack/react-table";
import { type JSX } from "react";

/**
 * Renders a value with the searched words marked, by findable-ui's RankedCell.
 * @param cellContext - Cell context.
 * @returns The value, or EMPTY_VALUE for none.
 */
export function renderRankedValue(
  cellContext: CellContext<GeneSearchResult, string | null>
): JSX.Element | string {
  return cellContext.getValue() === null ? (
    EMPTY_VALUE
  ) : (
    <RankedCell {...cellContext} />
  );
}
