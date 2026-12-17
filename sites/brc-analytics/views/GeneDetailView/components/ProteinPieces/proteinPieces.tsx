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
import { EMPTY_VALUE } from "@repo/shared/services/genes/constants";
import { type JSX, useId } from "react";
import { SEVERAL_PROTEINS } from "./constants";
import { type PiecesOfProteinProps, type ProteinPiecesProps } from "./types";
import { getPiecesHeading } from "./utils";

/**
 * The pieces each of a gene's proteins is cut into, one list per protein, as
 * some viruses make them. Nothing is shown when no protein has pieces, and a
 * sentence about repeated pieces comes first when more than one has.
 * @param props - Component props.
 * @param props.proteins - The gene's proteins that have pieces.
 * @returns The lists, or null.
 */
export const ProteinPieces = ({
  proteins,
}: ProteinPiecesProps): JSX.Element | null => {
  if (proteins.length === 0) return null;
  return (
    <>
      {proteins.length > 1 && (
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
          {SEVERAL_PROTEINS}
        </Typography>
      )}
      {proteins.map((protein) => (
        <PiecesOfProtein key={protein.gff3RowId} protein={protein} />
      ))}
    </>
  );
};

/**
 * One protein's pieces: a heading naming the protein, and a table of each
 * piece's accession, product and NCBI's note.
 * @param props - Component props.
 * @param props.protein - The protein.
 * @returns The list.
 */
const PiecesOfProtein = ({ protein }: PiecesOfProteinProps): JSX.Element => {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId}>
      <Typography
        component="h3"
        id={headingId}
        variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}
      >
        {getPiecesHeading(protein)}
      </Typography>
      <TableContainer>
        <Table>
          <TableHead>
            <TableRow>
              <TableCell>Piece</TableCell>
              <TableCell>Product</TableCell>
              <TableCell>NCBI&apos;s note</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {protein.proteinPieces.map((piece) => (
              <TableRow key={piece.gff3RowId}>
                <TableCell>{piece.proteinAccession ?? EMPTY_VALUE}</TableCell>
                <TableCell>{piece.product ?? EMPTY_VALUE}</TableCell>
                <TableCell>{piece.note ?? EMPTY_VALUE}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
    </section>
  );
};
