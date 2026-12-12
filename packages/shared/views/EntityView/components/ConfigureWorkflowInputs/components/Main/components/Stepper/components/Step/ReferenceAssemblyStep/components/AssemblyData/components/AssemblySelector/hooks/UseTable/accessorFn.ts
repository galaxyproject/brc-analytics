import { LABEL } from "@databiosphere/findable-ui/lib/apis/azul/common/entities";
import type { AssemblyContract } from "@repo/shared/apis/types";
import {
  getGenomeIsolateText,
  getGenomeSerotypeText,
  getGenomeStrainText,
} from "@repo/shared/viewModelBuilders/viewModelBuilders";

/**
 * Returns the isolate value for an assembly, or LABEL.UNSPECIFIED if not available.
 * @param assembly - Assembly to get isolate from.
 * @returns The isolate value or LABEL.UNSPECIFIED.
 */
export function getAssemblyIsolate(assembly: AssemblyContract): string {
  return getGenomeIsolateText(assembly, LABEL.UNSPECIFIED);
}

/**
 * Returns the serotype value for an assembly, or LABEL.UNSPECIFIED if not available.
 * @param assembly - Assembly to get serotype from.
 * @returns The serotype value or LABEL.UNSPECIFIED.
 */
export function getAssemblySerotype(assembly: AssemblyContract): string {
  return getGenomeSerotypeText(assembly, LABEL.UNSPECIFIED);
}

/**
 * Returns the strain for an assembly, or LABEL.UNSPECIFIED if not available.
 * @param assembly - Assembly to get strain from.
 * @returns The strain value or LABEL.UNSPECIFIED.
 */
export function getAssemblyStrain(assembly: AssemblyContract): string {
  return getGenomeStrainText(assembly, LABEL.UNSPECIFIED);
}
