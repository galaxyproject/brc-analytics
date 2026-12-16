import { KeyValuePairs } from "@databiosphere/findable-ui/lib/components/common/KeyValuePairs/keyValuePairs";
import { OrganismAvatar } from "@ga2/components/OrganismAvatar/organismAvatar";
import { buildAssemblyDetails } from "@repo/shared/viewModelBuilders/viewModelBuilders";
import { StyledSection } from "@repo/shared/views/EntityView/components/KeyValueSection/keyValueSection.styles";
import { SectionTitle } from "@repo/shared/views/EntityView/ui/SectionTitle/sectionTitle";
import { type JSX } from "react";
import { type Props } from "./types";

/**
 * GA2-specific "Assembly Details" component for the side column of an entity view.
 * @param props - Component props.
 * @param props.assembly - Assembly.
 * @returns JSX element representing the assembly details section for GA2 assemblies.
 */
export const AssemblyDetails = ({ assembly }: Props): JSX.Element => {
  return (
    <StyledSection>
      <SectionTitle>Assembly Details</SectionTitle>
      <OrganismAvatar image={assembly.image} isThumbnail={false} />
      <KeyValuePairs {...buildAssemblyDetails(assembly)} />
    </StyledSection>
  );
};
