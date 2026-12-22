import { COLUMNS } from "@brc/views/GenesView/components/GeneSearchResults/table/columns";
import { COLUMN_ID } from "@brc/views/GenesView/components/GeneSearchResults/table/constants";
import { markSearchedWords } from "@brc/views/GenesView/components/GeneSearchResults/table/utils";
import { ROW_POSITION } from "@databiosphere/findable-ui/lib/components/Table/features/RowPosition/constants";
import { ROW_PREVIEW } from "@databiosphere/findable-ui/lib/components/Table/features/RowPreview/constants";
import { type GeneSearchResult } from "@repo/shared/services/genes/types";
import {
  getCoreRowModel,
  getFilteredRowModel,
  type Table,
  useReactTable,
} from "@tanstack/react-table";

/**
 * The results table, in the gene API's order, with the searched words as its
 * global filter.
 * @param results - The results.
 * @param searched - The words searched, space-separated.
 * @returns The table.
 */
export const useTable = (
  results: GeneSearchResult[],
  searched: string
): Table<GeneSearchResult> =>
  useReactTable<GeneSearchResult>({
    _features: [ROW_POSITION, ROW_PREVIEW],
    columns: COLUMNS,
    data: results,
    enableRowPosition: false,
    enableSorting: false,
    // Rank every column with an accessor, not only those whose first row's
    // value is a string, as a symbol or an other match may be null.
    getColumnCanGlobalFilter: () => true,
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    globalFilterFn: markSearchedWords,
    initialState: { columnVisibility: { [COLUMN_ID.OTHER_MATCH]: false } },
    state: { globalFilter: searched },
  });
