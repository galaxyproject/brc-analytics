import { STARTER_GENES } from "@brc/views/GenesView/constants";
import { StyledStack } from "@brc/views/GenesView/genesView.styles";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import {
  Table,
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

/**
 * Genes to start with, shown until a search is made, three of them with a
 * statement from BioNym's summary.
 * @returns The starter genes' table, after a line on what BioNym's statements
 * are.
 */
export const StarterGenes = (): JSX.Element => {
  return (
    <StyledStack>
      <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
        {BIONYM_INTRO}
      </Typography>
      <TableContainer>
        <Table>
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
        </Table>
      </TableContainer>
    </StyledStack>
  );
};
