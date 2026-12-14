import {
  ORGANISM_PLOIDY,
  WORKFLOW_PLOIDY,
  WORKFLOW_SCOPE,
} from "@repo/shared/apis/schema-types";
import type { WorkflowCategory } from "@repo/shared/apis/workflow";
import { buildAssemblyWorkflows } from "@repo/shared/workflow/assemblyWorkflows";
import { DIFFERENTIAL_EXPRESSION_ANALYSIS } from "@repo/shared/workflow/differentialExpressionAnalysis";
import { WorkflowCategoryId } from "../catalog/schema/generated/schema";
import type { BRCDataCatalogGenome } from "../sites/brc-analytics/apis/assembly";
import { buildWorkflowGates } from "./workflow/gates";

describe("buildAssemblyWorkflows", () => {
  const WORKFLOW_CATEGORIES: WorkflowCategory[] = [
    {
      category: "Mapped Reads",
      description: "desc",
      name: "mapped-reads",
      showComingSoon: false,
      workflows: [
        {
          assemblyCountMax: 1,
          assemblyCountMin: 1,
          iwcId: "iwc-any",
          parameters: [],
          ploidy: WORKFLOW_PLOIDY.ANY,
          scope: WORKFLOW_SCOPE.ASSEMBLY,
          taxonomyId: null,
          trsId: "#trs-any",
          workflowDescription: "any compatible",
          workflowName: "ANY Workflow",
        },
        {
          assemblyCountMax: 1,
          assemblyCountMin: 1,
          iwcId: "iwc-haploid-999",
          parameters: [],
          ploidy: WORKFLOW_PLOIDY.HAPLOID,
          scope: WORKFLOW_SCOPE.ASSEMBLY,
          taxonomyId: "999",
          trsId: "#trs-haploid",
          workflowDescription: "haploid",
          workflowName: "HAPLOID Workflow",
        },
      ],
    },
    {
      category: "Variant Analysis",
      description: "desc",
      name: "variant-analysis",
      showComingSoon: true,
      workflows: [
        {
          assemblyCountMax: 1,
          assemblyCountMin: 1,
          iwcId: "iwc-diploid-not-lineage",
          parameters: [],
          ploidy: WORKFLOW_PLOIDY.DIPLOID,
          scope: WORKFLOW_SCOPE.ASSEMBLY,
          taxonomyId: "not-in-lineage",
          trsId: "#trs-diploid",
          workflowDescription: "diploid",
          workflowName: "DIPLOID Workflow",
        },
      ],
    },
    {
      category: "Omit Me",
      description: "desc",
      name: "omit-me",
      showComingSoon: false,
      workflows: [
        {
          assemblyCountMax: 1,
          assemblyCountMin: 1,
          iwcId: "iwc-haploid-other",
          parameters: [],
          ploidy: WORKFLOW_PLOIDY.HAPLOID,
          scope: WORKFLOW_SCOPE.ASSEMBLY,
          taxonomyId: "other",
          trsId: "#trs-other",
          workflowDescription: "incompatible haploid",
          workflowName: "HAPLOID Other",
        },
      ],
    },
    {
      category: "TRANSCRIPTOMICS",
      description: "desc",
      name: "transcriptomics",
      showComingSoon: false,
      workflows: [
        {
          assemblyCountMax: 1,
          assemblyCountMin: 1,
          iwcId: "iwc-transcriptomics-any",
          parameters: [],
          ploidy: WORKFLOW_PLOIDY.ANY,
          scope: WORKFLOW_SCOPE.ASSEMBLY,
          taxonomyId: null,
          trsId: "#trs-transcriptomics",
          workflowDescription: "transcriptomics workflow",
          workflowName: "RNA-seq Workflow",
        },
      ],
    },
  ];

  const DIPLOID_ASSEMBLY: BRCDataCatalogGenome = {
    accession: "AC",
    annotationStatus: null,
    assemblyName: null,
    chromosomes: null,
    collectionLocation: null,
    coverage: null,
    galaxyDatacacheUrl: null,
    gcPercent: null,
    geneModelUrl: null,
    isRef: "Yes",
    isolateName: null,
    length: 0,
    level: "scaffold",
    lineageTaxonomyIds: ["999"],
    ncbiTaxonomyId: "123",
    otherNames: [],
    otherTaxa: null,
    ploidy: [ORGANISM_PLOIDY.DIPLOID],
    priority: null,
    priorityPathogenName: null,
    releaseDate: "2026-06-24",
    scaffoldCount: null,
    scaffoldL50: null,
    scaffoldN50: null,
    speciesTaxonomyId: "123",
    strainName: null,
    taxonomicGroup: [],
    taxonomicLevelClass: "",
    taxonomicLevelDomain: "",
    taxonomicLevelFamily: "",
    taxonomicLevelGenus: "",
    taxonomicLevelIsolate: "",
    taxonomicLevelKingdom: "",
    taxonomicLevelOrder: "",
    taxonomicLevelPhylum: "",
    taxonomicLevelRealm: "",
    taxonomicLevelSerotype: "",
    taxonomicLevelSpecies: "",
    taxonomicLevelStrain: "",
    ucscBrowserUrl: null,
  };

  test("filters and sorts workflow categories", () => {
    const result = buildAssemblyWorkflows(
      DIPLOID_ASSEMBLY,
      WORKFLOW_CATEGORIES,
      buildWorkflowGates()
    );

    expect(result.map((c) => c.category)).toEqual([
      "Mapped Reads",
      "TRANSCRIPTOMICS",
      "Variant Analysis",
    ]);

    expect(result[0].workflows.map((w) => w.iwcId)).toEqual(["iwc-any"]);
    expect(result[2].workflows).toHaveLength(0);
    expect(result.find((c) => c.category === "Omit Me")).toBeUndefined();
  });

  test("includes differential expression workflow as first in transcriptomics", () => {
    const result = buildAssemblyWorkflows(
      DIPLOID_ASSEMBLY,
      WORKFLOW_CATEGORIES,
      buildWorkflowGates()
    );

    const transcriptomics = result.find(
      ({ category }) => category === WorkflowCategoryId.TRANSCRIPTOMICS
    );

    expect(transcriptomics).toBeDefined();
    expect(transcriptomics?.workflows[0].trsId).toBe(
      DIFFERENTIAL_EXPRESSION_ANALYSIS.trsId
    );
    expect(transcriptomics?.workflows[0].workflowName).toBe(
      DIFFERENTIAL_EXPRESSION_ANALYSIS.workflowName
    );
  });
});
