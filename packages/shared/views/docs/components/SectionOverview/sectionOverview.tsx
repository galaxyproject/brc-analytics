import { CardTitle } from "@databiosphere/findable-ui/lib/components/common/Card/components/CardTitle/cardTitle";
import { TYPOGRAPHY_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/typography";
import { CardMedia, Stack, Typography } from "@mui/material";
import { CardActionArea } from "@repo/shared/components/CardActionArea/cardActionArea";
import { type JSX } from "react";
import {
  StyledCard,
  StyledStack,
  StyledTitlePanel,
} from "./sectionOverview.styles";
import { type Props } from "./types";

export const SectionOverview = ({ overview }: Props): JSX.Element | null => {
  if (!overview) return null;
  return (
    <StyledStack useFlexGap>
      {overview.map(({ date, href, image, speaker, target, title }) => {
        const imageSrc = typeof image?.src === "string" ? image.src : undefined;
        return (
          <StyledCard key={String(title)} elevation={0}>
            <CardActionArea href={href} target={target}>
              {imageSrc ? (
                <CardMedia alt={title} component="img" src={imageSrc} />
              ) : (
                <StyledTitlePanel>
                  <div className="panel-inner">
                    <h4 className="panel-title">{title}</h4>
                    {speaker && <p className="panel-speaker">{speaker}</p>}
                    <p className="panel-date">{date}</p>
                  </div>
                </StyledTitlePanel>
              )}
              {imageSrc && (
                <Stack spacing={3} useFlexGap>
                  <CardTitle>{title}</CardTitle>
                  <Typography
                    color={TYPOGRAPHY_PROPS.COLOR.INK_LIGHT}
                    variant={TYPOGRAPHY_PROPS.VARIANT.BODY_LARGE_400}
                  >
                    {date}
                  </Typography>
                </Stack>
              )}
              {target === "_blank" && (
                <span className="sr-only">(opens in a new tab)</span>
              )}
            </CardActionArea>
          </StyledCard>
        );
      })}
    </StyledStack>
  );
};
