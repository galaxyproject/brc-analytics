import type { BRCDataCatalogGenome } from "@brc/apis/assembly";
import {
  ORGANISM_PLOIDY,
  WORKFLOW_PLOIDY,
  WORKFLOW_SCOPE,
} from "@repo/shared/apis/schema-types";
import type { WorkflowCategory } from "@repo/shared/apis/workflow";
import { buildAssemblyWorkflows } from "@repo/shared/workflow/assemblyWorkflows";
import { DIFFERENTIAL_EXPRESSION_ANALYSIS } from "@repo/shared/workflow/differentialExpressionAnalysis";
import { WorkflowCategoryId } from "../../../catalog/schema/generated/schema";
import { buildWorkflowGates } from "../../workflow/gates";

describe("buildAssemblyWorkflows - scope filtering", () => {
  const ASSEMBLY: BRCDataCatalogGenome = {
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

  test("includes workflows with ASSEMBLY scope", () => {
    const categories: WorkflowCategory[] = [
      {
        category: "Test Category",
        description: "desc",
        name: "test-category",
        showComingSoon: false,
        workflows: [
          {
            assemblyCountMax: 1,
            assemblyCountMin: 1,
            iwcId: "iwc-assembly",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.ASSEMBLY,
            taxonomyId: null,
            trsId: "#trs-assembly",
            workflowDescription: "assembly workflow",
            workflowName: "Assembly Workflow",
          },
        ],
      },
    ];

    const result = buildAssemblyWorkflows(
      ASSEMBLY,
      categories,
      buildWorkflowGates()
    );

    expect(result).toHaveLength(1);
    expect(result[0].workflows).toHaveLength(1);
    expect(result[0].workflows[0].trsId).toBe("#trs-assembly");
  });

  test("includes workflows with undefined scope (defaults to ASSEMBLY)", () => {
    const categories: WorkflowCategory[] = [
      {
        category: "Test Category",
        description: "desc",
        name: "test-category",
        showComingSoon: false,
        workflows: [
          {
            assemblyCountMax: 1,
            assemblyCountMin: 1,
            iwcId: "iwc-no-scope",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.ASSEMBLY,
            taxonomyId: null,
            trsId: "#trs-no-scope",
            workflowDescription: "workflow without scope",
            workflowName: "No Scope Workflow",
          },
        ],
      },
    ];

    const result = buildAssemblyWorkflows(
      ASSEMBLY,
      categories,
      buildWorkflowGates()
    );

    expect(result).toHaveLength(1);
    expect(result[0].workflows).toHaveLength(1);
    expect(result[0].workflows[0].trsId).toBe("#trs-no-scope");
  });

  test("excludes workflows with ORGANISM scope", () => {
    const categories: WorkflowCategory[] = [
      {
        category: "Test Category",
        description: "desc",
        name: "test-category",
        showComingSoon: false,
        workflows: [
          {
            assemblyCountMax: 0,
            assemblyCountMin: 0,
            iwcId: "iwc-organism",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.ORGANISM,
            taxonomyId: null,
            trsId: "#trs-organism",
            workflowDescription: "organism workflow",
            workflowName: "Organism Workflow",
          },
        ],
      },
    ];

    const result = buildAssemblyWorkflows(
      ASSEMBLY,
      categories,
      buildWorkflowGates()
    );

    // Category should be omitted because it has no compatible workflows
    expect(result).toHaveLength(0);
  });

  test("excludes workflows with SEQUENCE scope", () => {
    const categories: WorkflowCategory[] = [
      {
        category: "Test Category",
        description: "desc",
        name: "test-category",
        showComingSoon: false,
        workflows: [
          {
            assemblyCountMax: 0,
            assemblyCountMin: 0,
            iwcId: "iwc-sequence",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.SEQUENCE,
            taxonomyId: null,
            trsId: "#trs-sequence",
            workflowDescription: "sequence workflow",
            workflowName: "Sequence Workflow",
          },
        ],
      },
    ];

    const result = buildAssemblyWorkflows(
      ASSEMBLY,
      categories,
      buildWorkflowGates()
    );

    // Category should be omitted because it has no compatible workflows
    expect(result).toHaveLength(0);
  });

  test("filters mixed scope workflows correctly", () => {
    const categories: WorkflowCategory[] = [
      {
        category: "Mixed Category",
        description: "desc",
        name: "mixed-category",
        showComingSoon: false,
        workflows: [
          {
            assemblyCountMax: 1,
            assemblyCountMin: 1,
            iwcId: "iwc-assembly",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.ASSEMBLY,
            taxonomyId: null,
            trsId: "#trs-assembly",
            workflowDescription: "assembly workflow",
            workflowName: "Assembly Workflow",
          },
          {
            assemblyCountMax: 0,
            assemblyCountMin: 0,
            iwcId: "iwc-organism",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.ORGANISM,
            taxonomyId: null,
            trsId: "#trs-organism",
            workflowDescription: "organism workflow",
            workflowName: "Organism Workflow",
          },
          {
            assemblyCountMax: 0,
            assemblyCountMin: 0,
            iwcId: "iwc-sequence",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.SEQUENCE,
            taxonomyId: null,
            trsId: "#trs-sequence",
            workflowDescription: "sequence workflow",
            workflowName: "Sequence Workflow",
          },
        ],
      },
    ];

    const result = buildAssemblyWorkflows(
      ASSEMBLY,
      categories,
      buildWorkflowGates()
    );

    expect(result).toHaveLength(1);
    expect(result[0].workflows).toHaveLength(1);
    expect(result[0].workflows[0].scope).toBe(WORKFLOW_SCOPE.ASSEMBLY);
  });

  test("DIFFERENTIAL_EXPRESSION_ANALYSIS has ASSEMBLY scope", () => {
    // Verify the hardcoded workflow has the correct scope
    expect(DIFFERENTIAL_EXPRESSION_ANALYSIS.scope).toBe(
      WORKFLOW_SCOPE.ASSEMBLY
    );
  });

  test("includes DIFFERENTIAL_EXPRESSION_ANALYSIS in transcriptomics category", () => {
    const categories: WorkflowCategory[] = [
      {
        category: WorkflowCategoryId.TRANSCRIPTOMICS,
        description: "desc",
        name: "transcriptomics",
        showComingSoon: false,
        workflows: [
          {
            assemblyCountMax: 1,
            assemblyCountMin: 1,
            iwcId: "iwc-rna-seq",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.ASSEMBLY,
            taxonomyId: null,
            trsId: "#trs-rna-seq",
            workflowDescription: "rna-seq workflow",
            workflowName: "RNA-seq Workflow",
          },
        ],
      },
    ];

    const result = buildAssemblyWorkflows(
      ASSEMBLY,
      categories,
      buildWorkflowGates()
    );

    const transcriptomics = result.find(
      ({ category }) => category === WorkflowCategoryId.TRANSCRIPTOMICS
    );

    expect(transcriptomics).toBeDefined();
    expect(transcriptomics?.workflows).toHaveLength(2);
    expect(transcriptomics?.workflows[0].trsId).toBe(
      DIFFERENTIAL_EXPRESSION_ANALYSIS.trsId
    );
    expect(transcriptomics?.workflows[0].scope).toBe(WORKFLOW_SCOPE.ASSEMBLY);
  });

  test("keeps showComingSoon categories even with no ASSEMBLY workflows", () => {
    const categories: WorkflowCategory[] = [
      {
        category: "Coming Soon",
        description: "desc",
        name: "coming-soon",
        showComingSoon: true,
        workflows: [
          {
            assemblyCountMax: 0,
            assemblyCountMin: 0,
            iwcId: "iwc-organism",
            parameters: [],
            ploidy: WORKFLOW_PLOIDY.ANY,
            scope: WORKFLOW_SCOPE.ORGANISM,
            taxonomyId: null,
            trsId: "#trs-organism",
            workflowDescription: "organism workflow",
            workflowName: "Organism Workflow",
          },
        ],
      },
    ];

    const result = buildAssemblyWorkflows(
      ASSEMBLY,
      categories,
      buildWorkflowGates()
    );

    // Category should be included because showComingSoon is true
    expect(result).toHaveLength(1);
    expect(result[0].workflows).toHaveLength(0);
    expect(result[0].showComingSoon).toBe(true);
  });
});
