import { GenesPanel } from "@brc/components/Genes/genes.styles";
import { ProteinPieces } from "@brc/views/GeneDetailView/components/ProteinPieces/proteinPieces";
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
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import { type JSX, useId } from "react";
import { type ProteinsAndTranscriptsProps } from "./types";
import { getNothingListed, getRows, hasPieces, hasProtein } from "./utils";

/**
 * The gene's proteins and transcripts. The protein columns are left out when
 * the gene has no protein, and the transcript columns when it has no
 * transcript, which a sentence then says. When it has neither, NCBI's note that
 * it has a frameshift follows, if there is one. The pieces that any protein is
 * cut into are listed last.
 * @param props - Component props.
 * @param props.gene - The gene's transcripts, coding sequences and frameshift
 * note.
 * @returns The section.
 */
export const ProteinsAndTranscripts = ({
  gene,
}: ProteinsAndTranscriptsProps): JSX.Element => {
  const headingId = useId();
  const rows = getRows(gene);
  const showProteins = rows.some(hasProtein);
  const showTranscripts = gene.transcripts.length > 0;

  return (
    <GenesPanel aria-labelledby={headingId} as="section">
      <SectionTitle
        component="h2"
        id={headingId}
        variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_SMALL}
      >
        Proteins and transcripts
      </SectionTitle>
      {rows.length > 0 && (
        <TableContainer>
          <Table>
            <TableHead>
              <TableRow>
                {showProteins && (
                  <>
                    <TableCell>Protein</TableCell>
                    <TableCell>Protein product</TableCell>
                  </>
                )}
                {showTranscripts && (
                  <>
                    <TableCell>Transcript</TableCell>
                    <TableCell>Transcript product</TableCell>
                  </>
                )}
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.gff3RowId}>
                  {showProteins && (
                    <>
                      <TableCell>
                        {row.proteinAccession ?? EMPTY_VALUE}
                      </TableCell>
                      <TableCell>{row.proteinProduct ?? EMPTY_VALUE}</TableCell>
                    </>
                  )}
                  {showTranscripts && (
                    <>
                      <TableCell>{row.transcriptId ?? EMPTY_VALUE}</TableCell>
                      <TableCell>
                        {row.transcriptProduct ?? EMPTY_VALUE}
                      </TableCell>
                    </>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}
      {!showTranscripts && (
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
          {showProteins
            ? "NCBI's file doesn't list a transcript for this gene."
            : getNothingListed(gene.frameshiftNote)}
        </Typography>
      )}
      <ProteinPieces proteins={rows.filter(hasPieces)} />
    </GenesPanel>
  );
};
