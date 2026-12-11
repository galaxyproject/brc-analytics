import { SectionHero } from "@repo/shared/components/layout/SectionHero/sectionHero";
import { type JSX } from "react";
import { BREADCRUMBS } from "./constants";

export const CuratedDatasetsView = (): JSX.Element => {
  return (
    <SectionHero
      breadcrumbs={BREADCRUMBS}
      head="Curated Datasets"
      subHead="Curated datasets are datasets produced from workflows using assemblies in the BRC Analytics catalog."
    />
  );
};
