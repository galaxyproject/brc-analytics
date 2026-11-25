import { useFeatureFlag } from "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Link, Typography } from "@mui/material";
import { FEATURE_FLAGS } from "@repo/shared/config/featureFlags";
import { useAssemblyAssets } from "@repo/shared/hooks/useAssemblyAssets";
import { formatDate } from "@repo/shared/utils/date-fns/utils";
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import dynamic from "next/dynamic";
import { type JSX, useMemo } from "react";
import { hasTracks, latestBundles } from "./components/JBrowseView/utils";
import { DownloadList, StyledPaper } from "./genomeBrowser.styles";
import { type Props } from "./types";
import { buildDownloads } from "./utils";

// JBrowse is large and browser-only, so it loads only once there are tracks
// to show.
const JBrowseView = dynamic(
  () =>
    import("./components/JBrowseView/jbrowseView").then(
      ({ JBrowseView }) => JBrowseView
    ),
  { ssr: false }
);

/**
 * The tracks the Galaxy asset catalog has published for an assembly, in a
 * genome browser, with the files it can't show as downloads. Renders nothing
 * unless the demo feature flag is on and something is published.
 * @param props - Component props.
 * @param props.accession - The assembly's accession.
 * @returns The genome browser section, or nothing.
 */
export const GenomeBrowser = ({ accession }: Props): JSX.Element | null => {
  const enabled = useFeatureFlag(FEATURE_FLAGS.DEMO);
  const assets = useAssemblyAssets(enabled ? accession : undefined);
  const showViewer = useMemo(
    () => (assets ? hasTracks(assets) : false),
    [assets]
  );
  const downloads = useMemo(
    () => (assets ? buildDownloads(assets) : []),
    [assets]
  );
  if (!enabled || !assets || (!showViewer && downloads.length === 0))
    return null;
  return (
    <StyledPaper>
      <SectionTitle component="h2">Genome browser</SectionTitle>
      {showViewer && (
        <JBrowseView
          assets={assets}
          // New bundles need a new view state.
          key={latestBundles(assets)
            .map(({ bundle_id }) => bundle_id)
            .join(" ")}
        />
      )}
      {downloads.length > 0 && (
        <>
          <Typography
            component="h3"
            variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}
          >
            Downloads
          </Typography>
          <DownloadList>
            {downloads.map(({ filename, producer, publishedAt, url }) => (
              <li key={url}>
                <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
                  <Link href={url}>{filename}</Link>
                  {` from ${producer}, published ${formatDate(new Date(publishedAt))}`}
                </Typography>
              </li>
            ))}
          </DownloadList>
        </>
      )}
    </StyledPaper>
  );
};
