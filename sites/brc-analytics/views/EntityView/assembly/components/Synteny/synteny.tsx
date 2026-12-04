import { SectionPaper } from "@brc/views/EntityView/assembly/components/assets/assets.styles";
import { useFeatureFlag } from "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag";
import { MenuItem, TextField } from "@mui/material";
import { FEATURE_FLAGS } from "@repo/shared/config/featureFlags";
import { useAssemblyAssets } from "@repo/shared/hooks/useAssemblyAssets";
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import { type JSX, useMemo, useState } from "react";
import { ComparisonView } from "./components/ComparisonView/comparisonView";
import { useHeldHeight } from "./hooks/useHeldHeight";
import { ComparisonBox, HeldBox } from "./synteny.styles";
import { type Props } from "./types";
import { assemblyLabel, comparisonLabel, listComparisons } from "./utils";

/**
 * The comparisons of this assembly with others that the Galaxy asset catalog
 * has published, one at a time, as a dotplot and a linear synteny view.
 * Renders nothing unless the demo feature flag is on and a
 * comparison is published.
 * @param props - Component props.
 * @param props.accession - The assembly's accession.
 * @param props.assemblyNames - Display names of assemblies it may be compared
 * with, by accession.
 * @returns The synteny section, or nothing.
 */
export const Synteny = ({
  accession,
  assemblyNames,
}: Props): JSX.Element | null => {
  const enabled = useFeatureFlag(FEATURE_FLAGS.DEMO);
  const assets = useAssemblyAssets(enabled ? accession : undefined);
  const comparisons = useMemo(
    () => (assets ? listComparisons(assets, assemblyNames) : []),
    [assemblyNames, assets]
  );
  const [selected, setSelected] = useState<string>();
  // A new comparison remounts JBrowse, and while it loads the section would
  // shrink and pull the page's scroll position up with it.
  const { hold, minHeight, ref } = useHeldHeight();
  if (!enabled || comparisons.length === 0) return null;
  const comparison =
    comparisons.find(({ bundle }) => bundle.bundle_id === selected) ??
    comparisons[0];
  return (
    <SectionPaper>
      <SectionTitle component="h2">Synteny</SectionTitle>
      <TextField
        label={`Compare ${assemblyLabel(comparison.self)} with`}
        onChange={(event): void => {
          hold();
          setSelected(event.target.value);
        }}
        select
        size="small"
        value={comparison.bundle.bundle_id}
      >
        {comparisons.map((c) => (
          <MenuItem key={c.bundle.bundle_id} value={c.bundle.bundle_id}>
            {comparisonLabel(c, comparisons)}
          </MenuItem>
        ))}
      </TextField>
      <HeldBox style={{ minHeight }}>
        <ComparisonBox ref={ref}>
          <ComparisonView
            comparison={comparison}
            // A new comparison starts from its own default pair. Both of its
            // assemblies' pages list the same bundle, from opposite sides.
            key={`${accession} ${comparison.bundle.bundle_id}`}
          />
        </ComparisonBox>
      </HeldBox>
    </SectionPaper>
  );
};
