import { type DifferenceStripsProps } from "@brc/views/GeneDetailView/components/VariationPanel/types";
import {
  Axis,
  Divider,
  Mark,
  Strip,
  StripLabel,
  Strips,
} from "@brc/views/GeneDetailView/components/VariationPanel/variationPanel.styles";
import { formatNumber } from "@repo/shared/viewModelBuilders/viewModelBuilders";
import { Fragment, type JSX } from "react";

/**
 * A strip for each strain along the reference's protein, marking where the
 * strain's amino acid differs from the reference's; the strains listed apart
 * come last, below a line. Each mark's title gives its position.
 * @param props - Component props.
 * @param props.proteinLength - The reference's protein length.
 * @param props.reference - The reference's label.
 * @param props.strains - Each strain's differences.
 * @returns The strips.
 */
export const DifferenceStrips = ({
  proteinLength,
  reference,
  strains,
}: DifferenceStripsProps): JSX.Element => {
  const firstSeparate = strains.findIndex((s) => s.separate);
  return (
    <Strips>
      {strains.map(({ positions, separate, strain }, index) => (
        <Fragment key={strain}>
          {index === firstSeparate && index > 0 && <Divider />}
          <StripLabel>{strain}</StripLabel>
          <Strip
            aria-label={`${strain} differs from ${reference} at ${positions.length} positions`}
            preserveAspectRatio="none"
            role="img"
            viewBox={`0 0 ${proteinLength} 1`}
          >
            {positions.map((position) => (
              <Mark
                data-position={position}
                key={position}
                separate={separate}
                vectorEffect="non-scaling-stroke"
                x1={position - 0.5}
                x2={position - 0.5}
                y1={0}
                y2={1}
              >
                <title>{`Position ${formatNumber(position)}`}</title>
              </Mark>
            ))}
          </Strip>
        </Fragment>
      ))}
      <Axis>
        <span>1</span>
        <span>{formatNumber(proteinLength)}</span>
      </Axis>
    </Strips>
  );
};
