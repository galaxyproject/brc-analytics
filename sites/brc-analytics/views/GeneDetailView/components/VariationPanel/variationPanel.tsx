import { GenesPanel } from "@brc/components/Genes/genes.styles";
import { Link as FindableLink } from "@databiosphere/findable-ui/lib/components/Links/components/Link/link";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Link, Typography } from "@mui/material";
import { formatNumber } from "@repo/shared/viewModelBuilders/viewModelBuilders";
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import { type JSX, useId } from "react";
import { DifferenceStrips } from "./components/DifferenceStrips/differenceStrips";
import { PositionTable } from "./components/PositionTable/positionTable";
import { type VariationPanelProps } from "./types";
import {
  getBetweenCaption,
  getGeneAlignmentUrl,
  getSeparateText,
  getStrainDifferences,
  joinStrains,
} from "./utils";
import { Downloads, SeparateDifferences } from "./variationPanel.styles";

/**
 * Where the gene's protein differs between strains: a strip for each strain,
 * then a table of the positions, with the strains listed apart in a table of
 * their own, and the alignment to download.
 * @param props - Component props.
 * @param props.geneUid - The gene's UID.
 * @param props.variation - Where its protein differs between strains.
 * @returns The section.
 */
export const VariationPanel = ({
  geneUid,
  variation,
}: VariationPanelProps): JSX.Element => {
  const headingId = useId();
  const { between, proteinLength, reference, separateOnly, strains } =
    variation;
  const separate = joinStrains(variation.separateStrains);
  const same = between.length === 0 && separateOnly.length === 0;

  return (
    <GenesPanel aria-labelledby={headingId} as="section">
      <SectionTitle
        component="h2"
        id={headingId}
        variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_SMALL}
      >
        Where strains differ
      </SectionTitle>
      <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}>
        The protein compared across {strains.length} strains, at each of{" "}
        {reference}&apos;s {formatNumber(proteinLength)} amino acids, from the{" "}
        <FindableLink
          label="P. vivax pangenome project's alignments"
          url={variation.sourceUrl}
        />
        . Each letter is an amino acid; bold ones differ from {reference}
        &apos;s. Gaps, stops and unknown amino acids aren&apos;t counted. These
        are reference genomes, not field samples, so this shows where they
        differ, not how common each difference is.
      </Typography>
      {same ? (
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
          The {strains.length} strains don&apos;t differ.
        </Typography>
      ) : (
        <>
          <DifferenceStrips
            proteinLength={proteinLength}
            reference={reference}
            strains={getStrainDifferences(variation)}
          />
          {between.length > 0 ? (
            <PositionTable
              caption={getBetweenCaption(between.length, separate)}
              positions={between}
              strains={strains}
            />
          ) : (
            <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
              Apart from {separate}, the strains don&apos;t differ.
            </Typography>
          )}
          {separateOnly.length > 0 && (
            <SeparateDifferences>
              <summary>{getSeparateText(variation).summary}</summary>
              <PositionTable
                caption={getSeparateText(variation).caption}
                positions={separateOnly}
                strains={strains}
              />
            </SeparateDifferences>
          )}
        </>
      )}
      <Downloads>
        <li>
          <Link href={getGeneAlignmentUrl(geneUid, "protein")}>
            Download the protein alignment (FASTA)
          </Link>
        </li>
        <li>
          <Link href={getGeneAlignmentUrl(geneUid, "codon")}>
            Download the DNA alignment, by codon (FASTA)
          </Link>
        </li>
      </Downloads>
    </GenesPanel>
  );
};
