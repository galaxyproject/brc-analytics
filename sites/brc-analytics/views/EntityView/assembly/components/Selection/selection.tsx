import { HyphaeonSelectionReportView } from "@brc/components/HyphaeonSelection/hyphaeonSelectionReport";
import {
  formatLrt,
  formatOutcomeLabel,
} from "@brc/components/HyphaeonSelection/utils";
import { SectionPaper } from "@brc/views/EntityView/assembly/components/assets/assets.styles";
import { useFeatureFlag } from "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { MenuItem, Stack, TextField, Typography } from "@mui/material";
import { FEATURE_FLAGS } from "@repo/shared/config/featureFlags";
import {
  useAssemblySelection,
  useGeneSelectionQuery,
} from "@repo/shared/hooks/useGeneSelection";
import { type AssemblySelectionGene } from "@repo/shared/services/genes/selectionTypes";
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import { type JSX, useState } from "react";

export interface SelectionProps {
  accession: string;
}

/**
 * Concise dropdown label for one gene in the assembly selection picker.
 * @param gene - Manifest-only selection summary.
 * @returns Label showing locus tag, outcome, and peak LRT.
 */
function geneOptionLabel(gene: AssemblySelectionGene): string {
  const maxLrt =
    typeof gene.properties.max_lrt === "number"
      ? ` · max LRT ${formatLrt(gene.properties.max_lrt)}`
      : "";
  const outcome = formatOutcomeLabel(gene.properties.outcome);
  return `${gene.locusTag} -- ${outcome}${maxLrt}`;
}

/**
 * Published HyphAeon MEME gene selection reports for this assembly, one gene
 * at a time. Renders nothing unless the demo feature flag is on and at least
 * one gene bundle is published for the assembly.
 * @param props - Component props.
 * @param props.accession - The assembly accession.
 * @returns The selection analysis section, or null.
 */
export const Selection = ({
  accession,
}: SelectionProps): JSX.Element | null => {
  const enabled = useFeatureFlag(FEATURE_FLAGS.DEMO);
  const summary = useAssemblySelection(enabled ? accession : undefined);
  const genes = summary?.genes ?? [];
  const [selectedUid, setSelectedUid] = useState<string>();
  const activeGene =
    genes.find((g) => g.geneUid === selectedUid) ?? genes[0] ?? null;
  const selectionQuery = useGeneSelectionQuery(
    enabled && activeGene ? activeGene.geneUid : undefined
  );

  if (!enabled || !activeGene) return null;

  return (
    <SectionPaper>
      <Stack spacing={2}>
        <SectionTitle component="h2">
          Selection analysis (HyphAeon)
        </SectionTitle>
        <TextField
          label="Analyzed gene"
          onChange={(event): void => setSelectedUid(event.target.value)}
          select
          size="small"
          value={activeGene.geneUid}
        >
          {genes.map((gene) => (
            <MenuItem key={gene.geneUid} value={gene.geneUid}>
              {geneOptionLabel(gene)}
            </MenuItem>
          ))}
        </TextField>
        {selectionQuery.status === "ready" && (
          <HyphaeonSelectionReportView report={selectionQuery.report} />
        )}
        {selectionQuery.status === "loading" && (
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}
          >
            Loading HyphAeon MEME report for {activeGene.locusTag}…
          </Typography>
        )}
        {(selectionQuery.status === "unavailable" ||
          selectionQuery.status === "not_found") && (
          <Typography
            color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
            variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}
          >
            Selection report for {activeGene.locusTag} is unavailable right now.
          </Typography>
        )}
      </Stack>
    </SectionPaper>
  );
};
