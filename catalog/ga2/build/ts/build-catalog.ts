import type { WorkflowCategory } from "@repo/shared/apis/workflow";
import fsp from "fs/promises";
import { type GA2AssemblyEntity } from "../../../../sites/ga2/apis/assembly";
import { type GA2OrganismEntity } from "../../../../sites/ga2/apis/organism";
import { getOrganismId } from "../../../../sites/ga2/apis/utils";
import {
  buildWorkflowAssemblyMappings,
  generateWorkflowMappingsQC,
} from "../../../build/ts/build-workflow-mappings";
import {
  getMaxDefined,
  incrementValue,
  readJsonFile,
  saveJson,
  verifyUniqueIds,
} from "../../../build/ts/utils";
import { buildAssemblies } from "./build-assemblies";

buildCatalog();

async function buildCatalog(): Promise<void> {
  const genomes = await buildAssemblies();
  const organisms = buildOrganisms(genomes);

  console.log("Assemblies:", genomes.length);
  await saveJson("catalog/ga2/output/assemblies.json", genomes);

  console.log("Organisms:", organisms.length);
  await saveJson("catalog/ga2/output/organisms.json", organisms);

  // Read workflows JSON at runtime to avoid E2BIG error
  // NOTE: This creates a build ordering dependency - BRC catalog must be built
  // before GA2 catalog since GA2 reads catalog/output/workflows.json (a BRC artifact).
  // Do not rearrange build steps without ensuring workflows.json exists first.
  const workflowCategories = await readJsonFile<WorkflowCategory[]>(
    "catalog/output/workflows.json"
  );

  // Compute and save workflow-assembly mappings (using shared utility)
  const mappings = buildWorkflowAssemblyMappings(workflowCategories, genomes);
  console.log("Workflow-Assembly Mappings:", mappings.length);
  await saveJson(
    "catalog/ga2/output/workflow-assembly-mappings.json",
    mappings
  );

  // Generate workflow mappings QC report (pass "GA2" as site name)
  const qcReport = generateWorkflowMappingsQC(
    mappings,
    workflowCategories,
    "GA2",
    genomes
  );
  await fsp.writeFile(
    "catalog/ga2/output/qc-report.workflow-mappings.md",
    qcReport
  );

  console.log("Done");
}

function buildOrganisms(genomes: GA2AssemblyEntity[]): GA2OrganismEntity[] {
  const organismsByTaxonomyId = new Map<string, GA2OrganismEntity>();
  for (const genome of genomes) {
    organismsByTaxonomyId.set(
      genome.speciesTaxonomyId,
      buildOrganism(organismsByTaxonomyId.get(genome.speciesTaxonomyId), genome)
    );
  }
  const sortedRows = Array.from(organismsByTaxonomyId.values()).sort((a, b) =>
    a.ncbiTaxonomyId.localeCompare(b.ncbiTaxonomyId)
  );
  verifyUniqueIds("organism", sortedRows, getOrganismId);
  return sortedRows;
}

function buildOrganism(
  organism: GA2OrganismEntity | undefined,
  genome: GA2AssemblyEntity
): GA2OrganismEntity {
  return {
    assemblyCount: incrementValue(organism?.assemblyCount),
    assemblyTaxonomyIds: Array.from(
      new Set([...(organism?.assemblyTaxonomyIds ?? []), genome.ncbiTaxonomyId])
    ),
    genomes: [...(organism?.genomes ?? []), genome],
    image: organism?.image ?? genome.image,
    maxScaffoldN50: getMaxDefined(organism?.maxScaffoldN50, genome.scaffoldN50),
    ncbiTaxonomyId: genome.speciesTaxonomyId,
    taxonomicGroup: genome.taxonomicGroup,
    taxonomicLevelClass: genome.taxonomicLevelClass,
    taxonomicLevelDomain: genome.taxonomicLevelDomain,
    taxonomicLevelFamily: genome.taxonomicLevelFamily,
    taxonomicLevelGenus: genome.taxonomicLevelGenus,
    taxonomicLevelKingdom: genome.taxonomicLevelKingdom,
    taxonomicLevelOrder: genome.taxonomicLevelOrder,
    taxonomicLevelPhylum: genome.taxonomicLevelPhylum,
    taxonomicLevelSpecies: genome.taxonomicLevelSpecies,
    thumbnailUrl: organism?.thumbnailUrl ?? genome.thumbnailUrl,
    tolId: genome.tolId,
  };
}
