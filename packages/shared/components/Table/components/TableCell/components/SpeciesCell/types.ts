import type { LinkProps } from "@databiosphere/findable-ui/lib/components/Links/components/Link/link";
import type { PriorityChipColor } from "@repo/shared/components/PriorityChip/types";

export interface Props {
  ncbiTaxonomyId?: string;
  species: LinkProps;
  tags?: SpeciesTag[];
}

export interface SpeciesTag {
  color?: PriorityChipColor;
  label: string;
  tooltip?: string;
  value: string;
}
