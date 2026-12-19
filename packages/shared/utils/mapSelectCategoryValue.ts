import { LABEL } from "@databiosphere/findable-ui/lib/apis/azul/common/entities";
import { type SelectCategoryValue } from "@databiosphere/findable-ui/lib/common/entities";

/**
 * Returns select category value with formatted label.
 * @param formatLabel - Function to format label.
 * @returns select category value with formatted label.
 */
export function mapSelectCategoryValue(
  formatLabel: (label: string) => string
): (select: SelectCategoryValue) => SelectCategoryValue {
  return (selectCategoryValue: SelectCategoryValue) => {
    return {
      ...selectCategoryValue,
      label: formatLabel(selectCategoryValue.label),
    };
  };
}

/**
 * Returns the label, or "Unspecified" for the empty label of a missing value.
 * @param label - Label.
 * @returns label, or "Unspecified".
 */
export function mapUnspecifiedLabel(label: string): string {
  return label || LABEL.UNSPECIFIED;
}

/**
 * Labels a facet's missing value "Unspecified".
 */
export const mapUnspecifiedCategoryValue =
  mapSelectCategoryValue(mapUnspecifiedLabel);
