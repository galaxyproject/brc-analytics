import { LABEL } from "@databiosphere/findable-ui/lib/apis/azul/common/entities";
import type {
  AssemblyContract,
  OrganismContract,
} from "@repo/shared/apis/types";
import type {
  WorkflowAssemblyMapping,
  WorkflowCategory,
} from "@repo/shared/apis/workflow";
import { TAXON_ANY } from "@repo/shared/viewModelBuilders/constants";
import type { WorkflowGates } from "@repo/shared/workflow/gates";
import { UNCATALOGED_WORKFLOW_GROUPS } from "@repo/shared/workflow/listedWorkflows";
import { workflowMeetsAssemblyMinimum } from "@repo/shared/workflow/utils";
import type {
  WorkflowAssembly,
  WorkflowEntity,
  WorkflowTaxonomicLevelKey,
} from "./types";

/**
 * Finds the first assembly matching the given taxonomy ID from a pre-built index.
 * @param assemblyByTaxonomyId - Map of lineage taxonomy IDs to assemblies.
 * @param taxonomyId - Workflow taxonomy ID.
 * @returns Assembly matching the taxonomy ID, or undefined.
 */
function findAssemblyByTaxonomyId(
  assemblyByTaxonomyId: Map<string, AssemblyContract>,
  taxonomyId: string | null
): AssemblyContract | undefined {
  if (!taxonomyId) return undefined;
  return assemblyByTaxonomyId.get(taxonomyId);
}

/**
 * Returns the other names of the assembly, or ["Any"] if the assembly is undefined.
 * `otherNames` is only present on some assemblies; those without it return ["Any"].
 * Returns ["None"] when the assembly exists but has no other names.
 * Each name becomes its own filter facet bucket.
 * @param assembly - Assembly.
 * @returns The list of other names, ["None"], or ["Any"].
 */
function getOtherNames(assembly: AssemblyContract | undefined): string[] {
  // A missing otherNames field reads as ["Any"]; a present-but-empty
  // otherNames reads as ["None"].
  if (!assembly || assembly.otherNames === undefined) return [TAXON_ANY];
  return assembly.otherNames.length ? assembly.otherNames : ["None"];
}

/**
 * Returns a taxonomic level of the assembly: "Any" if the assembly is
 * undefined or its catalog lacks the level (as some catalogs lack realm), and
 * "Unspecified" if the assembly has none at that level.
 * @param assembly - Assembly.
 * @param key - Taxonomic level.
 * @returns The taxonomic level, "Any" or "Unspecified".
 */
function getTaxonomicLevel(
  assembly: AssemblyContract | undefined,
  key: WorkflowTaxonomicLevelKey
): string {
  const value = assembly?.[key];
  if (value === undefined) return TAXON_ANY;
  return value ?? LABEL.UNSPECIFIED;
}

/**
 * Utility function to transform workflow categories into a flat list of workflows.
 * Filters out workflows that have no compatible assemblies for the current site.
 * Differential Expression Analysis is included as an interim measure, and
 * Sequence Analysis workflows (Logan Search and Lexicmap) are appended; neither
 * is sourced from the catalog, and both gate through the same rules as the
 * rest.
 * Each workflow includes the properties of the workflow itself along with the name of its category and the compatible assembly (if any).
 * @param workflowCategories - An array of workflow categories, each containing an array of workflows.
 * @param mappings - Workflow-assembly mappings for the current site.
 * @param organisms - Organisms.
 * @param workflowGates - Feature-flag gating rules bound to the user's flag state.
 * @returns An array of workflows, where each workflow is a combination of a workflow and its category name.
 */
export function getWorkflows(
  workflowCategories: WorkflowCategory[],
  mappings: WorkflowAssemblyMapping[],
  organisms: OrganismContract[],
  workflowGates: WorkflowGates
): WorkflowEntity[] {
  const workflows: WorkflowEntity[] = [];

  const assemblyByTaxonomyId = indexAssemblyByTaxonomyId(organisms);

  // Create a lookup map from TRS ID to compatible assembly count.
  const compatibleCountByTrsId = new Map(
    mappings.map((m) => [m.workflowTrsId, m.compatibleAssemblyCount])
  );

  for (const category of workflowGates.filterCategories(workflowCategories)) {
    for (const workflow of category.workflows) {
      // Skip workflows whose minimum assembly requirement cannot be met.
      const count = compatibleCountByTrsId.get(workflow.trsId) ?? 0;
      if (!workflowMeetsAssemblyMinimum(workflow.assemblyCountMin, count)) {
        continue;
      }

      workflows.push({
        ...workflow,
        assembly: mapAssembly(
          findAssemblyByTaxonomyId(assemblyByTaxonomyId, workflow.taxonomyId)
        ),
        category: category.name,
        scope: String(workflow.scope),
        taxonomyId: workflow.taxonomyId ?? TAXON_ANY,
      } as WorkflowEntity);
    }
  }

  // Workflows outside the catalog (Differential Expression Analysis and the
  // Sequence Analysis workflows) are appended through the same gate as every
  // catalog workflow above.
  for (const {
    name,
    workflows: groupWorkflows,
  } of UNCATALOGED_WORKFLOW_GROUPS) {
    for (const workflow of workflowGates.filterWorkflows(groupWorkflows)) {
      workflows.push({
        ...workflow,
        assembly: mapAssembly(undefined),
        category: name,
        scope: String(workflow.scope),
        taxonomyId: TAXON_ANY,
      } as WorkflowEntity);
    }
  }

  return workflows;
}

/**
 * Indexes assemblies by their lineage taxonomy IDs for O(1) lookups.
 * Each lineage taxonomy ID maps to the first assembly that contains it.
 * @param organisms - Organisms.
 * @returns Map of lineage taxonomy ID to assembly.
 */
function indexAssemblyByTaxonomyId(
  organisms: OrganismContract[]
): Map<string, AssemblyContract> {
  const assemblyByTaxonomyId = new Map<string, AssemblyContract>();
  for (const organism of organisms) {
    for (const genome of (organism.genomes || []) as AssemblyContract[]) {
      for (const taxId of genome.lineageTaxonomyIds) {
        if (!assemblyByTaxonomyId.has(taxId)) {
          assemblyByTaxonomyId.set(taxId, genome);
        }
      }
    }
  }
  return assemblyByTaxonomyId;
}

/**
 * Maps an Assembly to the workflow assembly fields.
 * Includes all taxonomy fields plus site-specific fields (otherNames, taxonomicLevelRealm)
 * which are present at runtime for all sites but only typed on site-specific WorkflowEntity extensions.
 * If the assembly is undefined, returns default values for the properties.
 * @param assembly - The assembly to map.
 * @returns Assembly object for the WorkflowEntity.
 */
function mapAssembly(assembly: AssemblyContract | undefined): WorkflowAssembly {
  return {
    otherNames: getOtherNames(assembly),
    taxonomicLevelClass: getTaxonomicLevel(assembly, "taxonomicLevelClass"),
    taxonomicLevelDomain: getTaxonomicLevel(assembly, "taxonomicLevelDomain"),
    taxonomicLevelFamily: getTaxonomicLevel(assembly, "taxonomicLevelFamily"),
    taxonomicLevelGenus: getTaxonomicLevel(assembly, "taxonomicLevelGenus"),
    taxonomicLevelKingdom: getTaxonomicLevel(assembly, "taxonomicLevelKingdom"),
    taxonomicLevelOrder: getTaxonomicLevel(assembly, "taxonomicLevelOrder"),
    taxonomicLevelPhylum: getTaxonomicLevel(assembly, "taxonomicLevelPhylum"),
    taxonomicLevelRealm: getTaxonomicLevel(assembly, "taxonomicLevelRealm"),
    taxonomicLevelSpecies: assembly?.taxonomicLevelSpecies ?? TAXON_ANY,
  };
}
