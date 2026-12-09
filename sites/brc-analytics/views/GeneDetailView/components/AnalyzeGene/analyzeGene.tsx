import { GenesPanel } from "@brc/components/Genes/genes.styles";
import { ROUTES } from "@brc/routes/constants";
import { BUTTON_PRESETS } from "@databiosphere/findable-ui/lib/contracts/mui/Button/presets";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Button, Typography } from "@mui/material";
import { formatNumber } from "@repo/shared/viewModelBuilders/viewModelBuilders";
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import Link from "next/link";
import { type JSX, useId } from "react";
import { ActionList } from "./analyzeGene.styles";
import { type AnalyzeGeneProps } from "./types";

/**
 * What a reader can do with the gene: for now, search public sequencing runs
 * for its coding DNA.
 * @param props - Component props.
 * @param props.codingDnaBases - The length of the gene's coding DNA.
 * @param props.geneUid - The gene's UID.
 * @returns The section.
 */
export const AnalyzeGene = ({
  codingDnaBases,
  geneUid,
}: AnalyzeGeneProps): JSX.Element => {
  const headingId = useId();
  return (
    <GenesPanel aria-labelledby={headingId} as="section">
      <SectionTitle
        component="h2"
        id={headingId}
        variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_SMALL}
      >
        Analyze this gene
      </SectionTitle>
      <ActionList>
        <li>
          <div>
            <Typography
              component="h3"
              variant={TYPOGRAPHY_PROPS.VARIANT.BODY_500}
            >
              Where does this gene turn up in public data?
            </Typography>
            <Typography
              color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
              component="p"
              variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400_2_LINES}
            >
              Find public DNA and RNA sequencing runs that contain it. Uses the
              gene&apos;s longest coding sequence,{" "}
              {formatNumber(codingDnaBases)} bases.
            </Typography>
          </div>
          <Button
            {...BUTTON_PRESETS.PRIMARY_CONTAINED}
            component={Link}
            href={`${ROUTES.LOGAN_SEARCH}?gene=${geneUid}`}
          >
            Search with Logan
          </Button>
        </li>
      </ActionList>
    </GenesPanel>
  );
};
