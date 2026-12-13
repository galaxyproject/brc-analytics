import { GenesPanel } from "@brc/components/Genes/genes.styles";
import { BackPageHero as BackPageHeroLayout } from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/backPageView.styles";
import { BackPageHero } from "@databiosphere/findable-ui/lib/components/Layout/components/BackPage/components/BackPageHero/backPageHero";
import { Tabs } from "@databiosphere/findable-ui/lib/components/common/Tabs/tabs";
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
import { VariationPanel } from "./components/VariationPanel/variationPanel";
import { GENE_BREADCRUMBS, GENE_TAB, GENE_TAB_LABEL } from "./constants";
import {
  Field,
  FieldLabel,
  FieldList,
  FieldValue,
  GeneBackPageView,
  GeneTabBar,
  WideField,
} from "./geneDetailView.styles";
import { useGeneTab } from "./hooks/useGeneTab";
import { type GeneDetailViewProps, type GeneStatusViewProps } from "./types";
import {
  formatAnnotation,
  formatLocation,
  getActiveTab,
  getGeneTabs,
  getGeneTypeName,
  getNcbiGeneId,
  getNcbiGeneUrl,
  getPreviousIds,
  getProteinName,
  getUcscPositionUrl,
} from "./utils";

export const GeneDetailView = ({
  bionym,
  gene,
  variation,
}: GeneDetailViewProps): JSX.Element => {
  const tabs = getGeneTabs(bionym, variation);
  const { selectTab, tab } = useGeneTab(tabs);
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
          subTitle={getProteinName(gene)}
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
              <FieldLabel>Previous IDs</FieldLabel>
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
      {tabs.length > 1 && (
        <GeneTabBar>
          <Tabs
            onTabChange={(value): void => {
              selectTab(getActiveTab(String(value), tabs));
            }}
            tabs={tabs.map((value) => ({
              label: GENE_TAB_LABEL[value],
              value,
            }))}
            value={tab}
          />
        </GeneTabBar>
      )}
      {tab === GENE_TAB.OVERVIEW && (
        <>
          <ProteinsAndTranscripts gene={gene} />
          {bionym && bionym.summary.length > 0 && (
            <BionymSummary bionym={bionym} />
          )}
        </>
      )}
      {variation && tab === GENE_TAB.VARIATION && (
        <VariationPanel geneUid={gene.geneUid} variation={variation} />
      )}
      {bionym && <BionymSection bionym={bionym} tab={tab} />}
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
