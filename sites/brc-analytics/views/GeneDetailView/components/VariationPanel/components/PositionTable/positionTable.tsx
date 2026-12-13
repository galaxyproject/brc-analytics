import { type PositionTableProps } from "@brc/views/GeneDetailView/components/VariationPanel/types";
import { Differs } from "@brc/views/GeneDetailView/components/VariationPanel/variationPanel.styles";
import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
} from "@mui/material";
import { formatNumber } from "@repo/shared/viewModelBuilders/viewModelBuilders";
import { type JSX } from "react";

/**
 * A row for each position, with each strain's amino acid; those that differ
 * from the reference's are marked.
 * @param props - Component props.
 * @param props.caption - What the table lists.
 * @param props.positions - The positions.
 * @param props.strains - The strains, in the order of each position's
 * amino acids.
 * @returns The table.
 */
export const PositionTable = ({
  caption,
  positions,
  strains,
}: PositionTableProps): JSX.Element => {
  return (
    <TableContainer>
      <Table size="small" sx={{ captionSide: "top" }}>
        <caption>{caption}</caption>
        <TableHead>
          <TableRow>
            <TableCell>Position</TableCell>
            {strains.map((strain) => (
              <TableCell key={strain}>{strain}</TableCell>
            ))}
          </TableRow>
        </TableHead>
        <TableBody>
          {positions.map((position) => (
            <TableRow key={position.position}>
              <TableCell>{formatNumber(position.position)}</TableCell>
              {position.residues.map((residue, index) => (
                <TableCell key={strains[index]}>
                  {position.differs[index] ? (
                    <Differs>{residue}</Differs>
                  ) : (
                    residue
                  )}
                </TableCell>
              ))}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  );
};
