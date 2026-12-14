import type { AssemblyContract } from "@repo/shared/apis/types";
import type { Workflow, WorkflowCategory } from "@repo/shared/apis/workflow";

/**
 * Taxonomic levels a workflow row shows for its assembly, other than species.
 */
export type WorkflowTaxonomicLevelKey = Extract<
  keyof AssemblyContract,
  | "taxonomicLevelClass"
  | "taxonomicLevelDomain"
  | "taxonomicLevelFamily"
  | "taxonomicLevelGenus"
  | "taxonomicLevelKingdom"
  | "taxonomicLevelOrder"
  | "taxonomicLevelPhylum"
  | "taxonomicLevelRealm"
>;

export type BaseWorkflowAssembly = Record<
  | Exclude<WorkflowTaxonomicLevelKey, "taxonomicLevelRealm">
  | "taxonomicLevelSpecies",
  string
>;

/**
 * Full assembly type including site-specific fields that are always computed
 * at runtime but only typed on site-specific WorkflowEntity extensions.
 */
export type WorkflowAssembly = BaseWorkflowAssembly & {
  otherNames: string[];
  taxonomicLevelRealm: string;
};

export type WorkflowEntity = Workflow &
  Pick<WorkflowCategory, "category"> & {
    assembly: BaseWorkflowAssembly;
    disabled?: boolean;
    scope: string;
  };
