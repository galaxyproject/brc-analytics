import { GenesPanel } from "@brc/components/Genes/genes.styles";
import { BackPageHero as BackPageHeroLayout } from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/backPageView.styles";
import { BackPageHero } from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/components/BackPageHero/backPageHero";
import { replaceParameters } from "@databiosphere/findable-ui/lib/utils/replaceParameters";
import { sanitizeEntityId } from "@repo/shared/apis/utils";
import { ROUTES } from "@repo/shared/routes/constants";
import { geneLabel, geneTitle } from "@repo/shared/services/genes/label";
import { GENOME_BROWSER_IMAGE_PROPS } from "@repo/shared/viewModelBuilders/constants";
import Link from "next/link";
import { type JSX } from "react";
import { AnalyzeGene } from "./components/AnalyzeGene/analyzeGene";
import { BionymSection } from "./components/BionymSection/bionymSection";
import { BionymSummary } from "./components/BionymSummary/bionymSummary";
import { OffSiteLink } from "./components/OffSiteLink/offSiteLink";
import { ProteinsAndTranscripts } from "./components/ProteinsAndTranscripts/proteinsAndTranscripts";
import { GENE_BREADCRUMBS } from "./constants";
import {
  Field,
  FieldLabel,
  FieldList,
  FieldValue,
  GeneBackPageView,
  WideField,
} from "./geneDetailView.styles";
import { type GeneDetailViewProps, type GeneStatusViewProps } from "./types";
import {
  describeProteinNames,
  formatAnnotation,
  formatLocation,
  getGeneTypeName,
  getNcbiGeneId,
  getNcbiGeneUrl,
  getPreviousIds,
  getProteinNames,
  getUcscPositionUrl,
} from "./utils";

export const GeneDetailView = ({
  bionym,
  gene,
}: GeneDetailViewProps): JSX.Element => {
  const assemblyHref = replaceParameters(ROUTES.GENOME, {
    entityId: sanitizeEntityId(gene.assemblyAccession),
  });
  const organismHref = replaceParameters(ROUTES.ORGANISM, {
    entityId: sanitizeEntityId(gene.organism.speciesTaxonomyId),
  });
  const geneType = getGeneTypeName(gene.biotype);
  const ncbiGeneId = getNcbiGeneId(gene.aliases);
  const previousIds = getPreviousIds(gene.aliases);

  return (
    <GeneBackPageView>
      <BackPageHeroLayout>
        <BackPageHero
          breadcrumbs={[
            ...GENE_BREADCRUMBS,
            { path: "", text: geneLabel(gene) },
          ]}
          subTitle={describeProteinNames(getProteinNames(gene))}
          title={geneTitle(gene)}
        />
      </BackPageHeroLayout>
      <GenesPanel>
        <FieldList>
          <Field>
            <FieldLabel>Organism</FieldLabel>
            <FieldValue>
              <Link href={organismHref}>{gene.organism.name}</Link>
            </FieldValue>
          </Field>
          {geneType && (
            <Field>
              <FieldLabel>Gene type</FieldLabel>
              <FieldValue>{geneType}</FieldValue>
            </Field>
          )}
          <Field>
            <FieldLabel>Assembly</FieldLabel>
            <FieldValue>
              <Link href={assemblyHref}>{gene.assemblyAccession}</Link>
            </FieldValue>
          </Field>
          {ncbiGeneId && (
            <Field>
              <FieldLabel>NCBI GeneID</FieldLabel>
              <FieldValue>
                <OffSiteLink
                  text={ncbiGeneId}
                  url={getNcbiGeneUrl(ncbiGeneId)}
                />
              </FieldValue>
            </Field>
          )}
          <WideField>
            <FieldLabel>Location</FieldLabel>
            <FieldValue>
              <OffSiteLink
                imageProps={GENOME_BROWSER_IMAGE_PROPS}
                text={formatLocation(gene.location)}
                url={getUcscPositionUrl(gene.ucscBrowserUrl, gene.location)}
              />
            </FieldValue>
          </WideField>
          {previousIds.length > 0 && (
            <WideField>
              <FieldLabel>Previous gene IDs</FieldLabel>
              <FieldValue>
                {previousIds.map((previousId) => (
                  <div key={previousId}>{previousId}</div>
                ))}
              </FieldValue>
            </WideField>
          )}
          <WideField>
            <FieldLabel>Annotation</FieldLabel>
            <FieldValue>{formatAnnotation(gene.provenance)}</FieldValue>
          </WideField>
        </FieldList>
      </GenesPanel>
      {gene.codingDnaBases !== null && (
        <AnalyzeGene
          codingDnaBases={gene.codingDnaBases}
          geneUid={gene.geneUid}
        />
      )}
      <ProteinsAndTranscripts gene={gene} />
      {bionym && bionym.summary.length > 0 && <BionymSummary bionym={bionym} />}
      {bionym && <BionymSection bionym={bionym} />}
    </GeneBackPageView>
  );
};

/**
 * The gene page while its gene is loading, or when gene data is unavailable.
 * @param props - Component props.
 * @param props.message - What to tell the reader.
 * @returns The page.
 */
export const GeneStatusView = ({
  message,
}: GeneStatusViewProps): JSX.Element => {
  return (
    <GeneBackPageView>
      <BackPageHeroLayout>
        <BackPageHero breadcrumbs={GENE_BREADCRUMBS} title="Gene" />
      </BackPageHeroLayout>
      <GenesPanel>{message}</GenesPanel>
    </GeneBackPageView>
  );
};
