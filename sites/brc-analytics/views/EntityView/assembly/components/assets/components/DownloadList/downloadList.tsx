import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { Link, Typography } from "@mui/material";
import { formatDate } from "@repo/shared/utils/date-fns/utils";
import { type JSX } from "react";
import { StyledList } from "./downloadList.styles";
import { type Props } from "./types";

/**
 * A section's downloads, each with the producer that made it and when it was
 * published.
 * @param props - Component props.
 * @param props.downloads - The downloads.
 * @returns The downloads heading and list.
 */
export const DownloadList = ({ downloads }: Props): JSX.Element => (
  <>
    <Typography
      component="h3"
      variant={TYPOGRAPHY_PROPS.VARIANT.HEADING_XSMALL}
    >
      Downloads
    </Typography>
    <StyledList>
      {downloads.map(({ filename, producer, publishedAt, url }) => (
        <li key={url}>
          <Typography variant={TYPOGRAPHY_PROPS.VARIANT.BODY_400}>
            <Link href={url}>{filename}</Link>
            {` from ${producer}, published ${formatDate(new Date(publishedAt))}`}
          </Typography>
        </li>
      ))}
    </StyledList>
  </>
);
