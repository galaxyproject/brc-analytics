import {
  type GeneVariation,
  type VariationPosition,
} from "@repo/shared/services/genes/types";

export interface VariationPanelProps {
  geneUid: string;
  variation: GeneVariation;
}

// The positions where one strain's amino acid isn't the reference's.
export interface StrainDifferences {
  positions: number[];
  // A strain whose differences are listed apart from the others'.
  separate: boolean;
  strain: string;
}

export interface DifferenceStripsProps {
  proteinLength: number;
  reference: string;
  strains: StrainDifferences[];
}

export interface PositionTableProps {
  caption: string;
  positions: VariationPosition[];
  strains: string[];
}
