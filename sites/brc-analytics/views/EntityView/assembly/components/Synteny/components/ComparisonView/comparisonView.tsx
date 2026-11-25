import { DownloadList } from "@brc/views/EntityView/assembly/components/GenomeBrowser/genomeBrowser.styles";
import { usePafSummary } from "@brc/views/EntityView/assembly/components/Synteny/hooks/usePafSummary";
import { type SequencePair } from "@brc/views/EntityView/assembly/components/Synteny/types";
import {
  assemblyLabel,
  buildComparisonDownloads,
  defaultPair,
  formatLength,
  rankPartners,
} from "@brc/views/EntityView/assembly/components/Synteny/utils";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Link, MenuItem, TextField, Typography } from "@mui/material";
import { formatDate } from "@repo/shared/utils/date-fns/utils";
import dynamic from "next/dynamic";
import { type JSX, useMemo, useState } from "react";
import { PairControls } from "./comparisonView.styles";
import { type Props } from "./types";

// JBrowse is large and browser-only, so it loads only once there's a
// comparison to show.
const SyntenyView = dynamic(
  () =>
    import("@brc/views/EntityView/assembly/components/Synteny/components/SyntenyView/syntenyView").then(
      ({ SyntenyView }) => SyntenyView
    ),
  { ssr: false }
);

/**
 * One comparison: a whole-genome dotplot, a linear synteny view of one
 * sequence pair the reader can change, and the comparison's files.
 * @param props - Component props.
 * @param props.comparison - The comparison.
 * @returns The comparison's views.
 */
export const ComparisonView = ({ comparison }: Props): JSX.Element => {
  const { other, self } = comparison;
  const summary = usePafSummary(comparison);
  const [chosen, setChosen] = useState<SequencePair>();
  const pair = useMemo(
    () => chosen ?? (summary ? defaultPair(summary) : undefined),
    [chosen, summary]
  );
  const partners = useMemo(
    () => (summary && pair ? rankPartners(summary, pair.self) : []),
    [pair, summary]
  );
  const downloads = useMemo(
    () => buildComparisonDownloads(comparison),
    [comparison]
  );
  return (
    <>
      <Typography
        component="h3"
        variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}
      >
        Whole genome
      </Typography>
      <SyntenyView comparison={comparison} />
      <Typography
        component="h3"
        variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}
      >
        Sequence pair
      </Typography>
      {summary && pair && (
        <>
          <PairControls>
            <TextField
              label={assemblyLabel(self)}
              onChange={(event): void => {
                const name = event.target.value;
                const best = rankPartners(summary, name)[0]?.name;
                if (best !== undefined) setChosen({ other: best, self: name });
              }}
              select
              size="small"
              value={pair.self}
            >
              {summary.self.map(({ length, name }) => (
                <MenuItem key={name} value={name}>
                  {`${name} (${formatLength(length)})`}
                </MenuItem>
              ))}
            </TextField>
            <TextField
              label={assemblyLabel(other)}
              onChange={(event): void =>
                setChosen({ other: event.target.value, self: pair.self })
              }
              select
              size="small"
              value={pair.other}
            >
              {partners.map(({ length, name }) => (
                <MenuItem key={name} value={name}>
                  {`${name} (${formatLength(length)}, ${formatLength(
                    summary.matches.get(pair.self)?.get(name) ?? 0
                  )} matching)`}
                </MenuItem>
              ))}
            </TextField>
          </PairControls>
          <SyntenyView comparison={comparison} pair={pair} />
        </>
      )}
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
  );
};
