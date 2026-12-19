import type { AssemblyContract } from "@repo/shared/apis/types";
import {
  getAssemblyIsolate,
  getAssemblySerotype,
  getAssemblyStrain,
} from "@repo/shared/views/EntityView/components/ConfigureWorkflowInputs/components/Main/components/Stepper/components/Step/ReferenceAssemblyStep/components/AssemblyData/components/AssemblySelector/hooks/UseTable/accessorFn";

// An assembly with no strain, serotype or isolate, as the catalog writes it.
const NO_NAMES = {
  isolateName: null,
  strainName: null,
  taxonomicLevelIsolate: null,
  taxonomicLevelSerotype: null,
  taxonomicLevelStrain: null,
} as unknown as AssemblyContract;

describe("assembly selector accessors", () => {
  test.each([
    ["strain", getAssemblyStrain],
    ["serotype", getAssemblySerotype],
    ["isolate", getAssemblyIsolate],
  ])("give Unspecified for a missing %s", (_, accessor) => {
    expect(accessor(NO_NAMES)).toBe("Unspecified");
  });

  test("give each name when present", () => {
    const assembly = {
      ...NO_NAMES,
      isolateName: "NB45",
      strainName: "Sal-1",
      taxonomicLevelSerotype: "O1",
    } as AssemblyContract;
    expect(getAssemblyStrain(assembly)).toBe("Sal-1");
    expect(getAssemblySerotype(assembly)).toBe("O1");
    expect(getAssemblyIsolate(assembly)).toBe("NB45");
  });
});
