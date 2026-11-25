import { type AssemblyContract } from "@repo/shared/apis/types";
import { type ComponentType, type ReactNode } from "react";

export interface Props<T extends AssemblyContract = AssemblyContract> {
  assembly: T;
  entityId: string;
  // Site-specific sections below the analysis options.
  mainContent?: ReactNode;
  SideComponent: ComponentType<{ assembly: T }>;
}
