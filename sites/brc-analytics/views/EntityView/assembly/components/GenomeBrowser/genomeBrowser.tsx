import { SectionPaper } from "@brc/views/EntityView/assembly/components/assets/assets.styles";
import { DownloadList } from "@brc/views/EntityView/assembly/components/assets/components/DownloadList/downloadList";
import { useFeatureFlag } from "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Button, Typography } from "@mui/material";
import { FEATURE_FLAGS } from "@repo/shared/config/featureFlags";
import { useAssemblyAssetsState } from "@repo/shared/hooks/useAssemblyAssets";
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import dynamic from "next/dynamic";
import { type JSX, useMemo, useState } from "react";
import { CollapsedPrompt } from "./genomeBrowser.styles";
import { useGenArkTracks } from "./hooks/useGenArkTracks";
import { type Props } from "./types";
import { configKey, mergeBrowserConfig, partitionLatest } from "./utils";

// JBrowse is large and browser-only, so it loads only once there are tracks
// to show (and, when only GenArk tracks exist, after the user opens it).
const JBrowseView = dynamic(
  () =>
    import("./components/JBrowseView/jbrowseView").then(
      ({ JBrowseView }) => JBrowseView
    ),
  { ssr: false }
);

const GENARK_FAILED_TEXT = "UCSC GenArk tracks couldn't be loaded.";

/**
 * The tracks the Galaxy asset catalog and UCSC GenArk hub provide for an
 * assembly, in a genome browser, with any non-track published files as
 * downloads. Opens automatically when published asset tracks exist; offers an
 * explicit button when only GenArk tracks are available so JBrowse stays off
 * the initial bundle for workflow-only visits.
 * @param props - Component props.
 * @param props.accession - The assembly's accession.
 * @returns The genome browser section, or nothing.
 */
export const GenomeBrowser = ({ accession }: Props): JSX.Element | null => {
  const enabled = useFeatureFlag(FEATURE_FLAGS.DEMO);
  const { assets, isSettled: assetsSettled } = useAssemblyAssetsState(
    enabled ? accession : undefined
  );
  const {
    genark,
    isError: genarkFailed,
    isSettled: genarkSettled,
  } = useGenArkTracks(enabled ? accession : undefined);
  const [openedAccession, setOpenedAccession] = useState<string>();
  const { downloads, tracks: assetTracks } = useMemo(
    () => (assets ? partitionLatest(assets) : { downloads: [], tracks: [] }),
    [assets]
  );
  const config = useMemo(
    () => mergeBrowserConfig(accession, assetTracks, genark),
    [accession, assetTracks, genark]
  );

  const hasAssetTracks = assetTracks.length > 0;
  const hasGenArkTracks = genark.tracks.length > 0;
  const bothSettled = assetsSettled && genarkSettled;
  if (!enabled || (!config && downloads.length === 0 && !genarkFailed))
    return null;
  // Wait for both asset and GenArk queries to settle before mounting JBrowse or
  // showing the GenArk-only prompt, preventing a prompt flash or remount.
  if (!bothSettled && downloads.length === 0) return null;

  const viewerOpen =
    Boolean(config) &&
    bothSettled &&
    (hasAssetTracks || openedAccession === accession);

  const trackNoun = genark.tracks.length === 1 ? "track" : "tracks";
  const summaryText = genark.defaultTrack
    ? `${genark.tracks.length} UCSC GenArk ${trackNoun} available (${genark.defaultTrack.name} shown by default).`
    : `${genark.tracks.length} UCSC GenArk ${trackNoun} available.`;

  return (
    <SectionPaper>
      <SectionTitle component="h2">Genome browser</SectionTitle>
      {viewerOpen && config && (
        <JBrowseView config={config} key={configKey(config)} />
      )}
      {!viewerOpen && bothSettled && !hasAssetTracks && hasGenArkTracks && (
        <CollapsedPrompt>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
            {summaryText}
          </Typography>
          <Button
            onClick={(): void => setOpenedAccession(accession)}
            size="small"
            variant="outlined"
          >
            Open genome browser
          </Button>
        </CollapsedPrompt>
      )}
      {genarkFailed && (
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
          {GENARK_FAILED_TEXT}
        </Typography>
      )}
      {downloads.length > 0 && <DownloadList downloads={downloads} />}
    </SectionPaper>
  );
};
