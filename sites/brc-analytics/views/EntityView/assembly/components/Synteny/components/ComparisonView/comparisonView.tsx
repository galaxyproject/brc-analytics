import { DownloadList } from "@brc/views/EntityView/assembly/components/assets/components/DownloadList/downloadList";
import { usePaf } from "@brc/views/EntityView/assembly/components/Synteny/hooks/usePaf";
import { type SequencePair } from "@brc/views/EntityView/assembly/components/Synteny/types";
import {
  assemblyLabel,
  buildComparisonDownloads,
  defaultPair,
  formatLength,
  rankPartners,
} from "@brc/views/EntityView/assembly/components/Synteny/utils";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { MenuItem, TextField, Typography } from "@mui/material";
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
 * One comparison: a whole-genome dotplot and a linear synteny view of one
 * sequence pair, in one JBrowse app under the pickers for the pair, and the
 * comparison's files.
 * @param props - Component props.
 * @param props.comparison - The comparison.
 * @returns The comparison's views.
 */
export const ComparisonView = ({ comparison }: Props): JSX.Element => {
  const { other, self } = comparison;
  const { location, problem, summary } = usePaf(comparison);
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
      {summary && pair && (
        <PairControls>
          <TextField
            label={`${assemblyLabel(self)} sequence`}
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
            label={`${assemblyLabel(other)} sequence`}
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
      )}
      {problem && (
        <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
          {`This alignment can't be shown: ${problem}.`}
        </Typography>
      )}
      {location && (
        <SyntenyView
          comparison={comparison}
          pafLocation={location}
          pair={pair}
        />
      )}
      <DownloadList downloads={downloads} />
    </>
  );
};
