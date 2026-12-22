import { getOtherMatch } from "@brc/views/GenesView/components/GeneSearchResults/utils";
import { geneLabel, geneSymbol } from "@repo/shared/services/genes/label";
import { type GeneSearchResult } from "@repo/shared/services/genes/types";
import { type ColumnDef } from "@tanstack/react-table";
import { GeneIdCell } from "./components/TableCell/components/GeneIdCell/geneIdCell";
import { ProteinNamesCell } from "./components/TableCell/components/ProteinNamesCell/proteinNamesCell";
import { COLUMN_ID } from "./constants";
import { renderRankedValue } from "./viewBuilder";

const GENE_ID: ColumnDef<GeneSearchResult, string> = {
  accessorFn: geneLabel,
  cell: GeneIdCell,
  header: "Gene ID",
  id: COLUMN_ID.GENE_ID,
  meta: { header: "Gene ID", width: { max: "auto", min: "140px" } },
};

const ORGANISM: ColumnDef<GeneSearchResult, string> = {
  accessorFn: (result) => result.organism.name,
  enableGlobalFilter: false,
  header: "Organism",
  id: COLUMN_ID.ORGANISM,
  meta: { header: "Organism", width: { max: "auto", min: "180px" } },
};

// Hidden: shown beneath the gene ID by GeneIdCell.
const OTHER_MATCH: ColumnDef<GeneSearchResult, string | undefined> = {
  accessorFn: (result) => getOtherMatch(result)?.value,
  id: COLUMN_ID.OTHER_MATCH,
};

// Searched as one value, one name per line; shown by ProteinNamesCell.
const PROTEIN_NAMES: ColumnDef<GeneSearchResult, string> = {
  accessorFn: (result) => result.proteinNames.join("\n"),
  cell: ProteinNamesCell,
  header: "Protein name",
  id: COLUMN_ID.PROTEIN_NAMES,
  meta: { header: "Protein name", width: { max: "1fr", min: "260px" } },
};

const SYMBOL: ColumnDef<GeneSearchResult, string | null> = {
  accessorFn: geneSymbol,
  cell: renderRankedValue,
  header: "Symbol",
  id: COLUMN_ID.SYMBOL,
  meta: { header: "Symbol", width: { max: "auto", min: "80px" } },
};

export const COLUMNS = [
  GENE_ID,
  SYMBOL,
  PROTEIN_NAMES,
  ORGANISM,
  OTHER_MATCH,
] as ColumnDef<GeneSearchResult, unknown>[];
