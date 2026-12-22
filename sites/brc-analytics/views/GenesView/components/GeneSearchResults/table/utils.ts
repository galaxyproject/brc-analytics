import { RANK_ITEM_OPTIONS } from "@databiosphere/findable-ui/lib/components/Table/columnDef/globalFilter/constants";
import {
  parseSearchTerms,
  rankColumnValue,
} from "@databiosphere/findable-ui/lib/components/Table/columnDef/globalFilter/utils";
import { type GeneSearchResult } from "@repo/shared/services/genes/types";
import { rankItem } from "@tanstack/match-sorter-utils";
import {
  type CellContext,
  type FilterFn,
  type RowData,
} from "@tanstack/react-table";

/**
 * A global filter that keeps every result, as the gene API has searched them,
 * and records each searchable cell that contains a searched word, so that
 * findable-ui's RankedCell marks the words in it.
 * @param row - Row.
 * @param _columnId - The column TanStack filters first; every column is ranked.
 * @param value - The words searched, space-separated.
 * @returns True.
 */
export const markSearchedWords: FilterFn<GeneSearchResult> = (
  row,
  _columnId,
  value
) => {
  const terms = parseSearchTerms(value);
  for (const { column } of row.getAllCells()) {
    if (!column.getCanGlobalFilter()) continue;
    row.columnFiltersMeta[column.id] = {
      passed: terms.some((term) => rankColumnValue(row, column.id, [term])),
    };
  }
  return true;
};

/**
 * Returns a partial CellContext for a value shown outside its column, as the
 * HCA Data Portal's getPartialCellContext does; pass the cell's row and table
 * with it.
 * @param value - Value.
 * @param columnId - Column identifier.
 * @returns Partial CellContext.
 */
export function getPartialCellContext<T extends RowData, TValue>(
  value: TValue,
  columnId: string
): CellContext<T, TValue> {
  return {
    column: { id: columnId },
    getValue: () => value,
  } as CellContext<T, TValue>;
}

/**
 * A result's protein names with the one the search matched first, then those
 * holding a searched word, then the rest, each group in the gene API's order.
 * @param names - The names, most common first.
 * @param matched - The value the search matched.
 * @param searched - The words searched, space-separated.
 * @returns The names, reordered.
 */
export function matchedFirst(
  names: string[],
  matched: string,
  searched: string
): string[] {
  const terms = parseSearchTerms(searched);
  const group = (name: string): number => {
    if (name === matched) return 0;
    return terms.some((term) => rankItem(name, term, RANK_ITEM_OPTIONS).passed)
      ? 1
      : 2;
  };
  return names
    .map((name) => ({ group: group(name), name }))
    .sort((a, b) => a.group - b.group)
    .map(({ name }) => name);
}
