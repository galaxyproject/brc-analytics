import {
  GENE_TABLE_GRID_TEMPLATE_COLUMNS,
  STARTER_GENES,
} from "@brc/views/GenesView/constants";
import { GridTable } from "@databiosphere/findable-ui/lib/components/Table/table.styles";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import {
  Stack,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from "@mui/material";
import { type JSX } from "react";
import { StarterGeneRow } from "./components/StarterGeneRow/starterGeneRow";
import { BIONYM_INTRO } from "./constants";
import { StyledGridPaper, StyledInset } from "./starterGenes.styles";

/**
 * Genes to start with, shown until a search is made, those BioNym has
 * summarized tagged.
 * @returns The starter genes' table, after a line on the BioNym tag.
 */
export const StarterGenes = (): JSX.Element => {
  return (
    <Stack spacing={4} useFlexGap>
      <StyledInset>
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
          {BIONYM_INTRO}
        </Typography>
      </StyledInset>
      <StyledGridPaper>
        <TableContainer>
          <GridTable gridTemplateColumns={GENE_TABLE_GRID_TEMPLATE_COLUMNS}>
            <TableHead>
              <TableRow>
                <TableCell>Gene ID</TableCell>
                <TableCell>Symbol</TableCell>
                <TableCell>Organism</TableCell>
                <TableCell>About</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {STARTER_GENES.map((gene) => (
                <StarterGeneRow gene={gene} key={gene.geneUid} />
              ))}
            </TableBody>
          </GridTable>
        </TableContainer>
      </StyledGridPaper>
    </Stack>
  );
};
