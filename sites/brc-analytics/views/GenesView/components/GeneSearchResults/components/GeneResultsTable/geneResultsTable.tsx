import { useTable } from "@brc/views/GenesView/components/GeneSearchResults/table/hooks/UseTable/hook";
import { Table } from "@repo/shared/components/Table/table";
import { type JSX } from "react";
import { type GeneResultsTableProps } from "./types";

/**
 * A gene search's results table.
 * @param props - Component props.
 * @param props.results - The results.
 * @param props.searched - The words searched, space-separated.
 * @returns The table.
 */
export const GeneResultsTable = ({
  results,
  searched,
}: GeneResultsTableProps): JSX.Element => {
  const table = useTable(results, searched);
  return <Table table={table} />;
};
