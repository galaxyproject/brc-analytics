import { type BRCDataCatalogGenome } from "@brc/apis/assembly";
import { config } from "@brc/config/config";
import { AssemblyJsonLd } from "@brc/views/EntityView/assembly/components/AssemblyJsonLd/assemblyJsonLd";
import { GenomeBrowser } from "@brc/views/EntityView/assembly/components/GenomeBrowser/genomeBrowser";
import { Side as BRCSide } from "@brc/views/EntityView/assembly/components/Side/brc/side";
import { Synteny } from "@brc/views/EntityView/assembly/components/Synteny/synteny";
import { buildAssemblyPageMeta } from "@repo/shared/meta/assembly/utils";
import { makeEntityStaticPaths } from "@repo/shared/services/staticGeneration/entity/staticPaths";
import { makeEntityStaticProps } from "@repo/shared/services/staticGeneration/entity/staticProps";
import type { EntityPageProps } from "@repo/shared/services/staticGeneration/entity/types";
import { AssemblyView } from "@repo/shared/views/AssemblyView/assemblyView";
import { type JSX } from "react";

const ENTITY_LIST_TYPE = "assemblies";

/**
 * Assembly detail page. Prerendered in full: the assembly record arrives via
 * props, so no entity list is loaded. In production, the page head carries
 * the assembly's schema.org Dataset record, for Google Dataset Search.
 * @param props - Page props.
 * @param props.data - Assembly.
 * @param props.entityId - Assembly entity ID.
 * @returns Assembly detail page.
 */
const Page = ({
  data,
  entityId,
}: EntityPageProps<BRCDataCatalogGenome>): JSX.Element => {
  if (!data) return <></>;

  return (
    <>
      <AssemblyJsonLd assembly={data} />
      <AssemblyView
        SideComponent={BRCSide}
        assembly={data}
        entityId={entityId}
        mainContent={
          <>
            <GenomeBrowser accession={data.accession} />
            <Synteny accession={data.accession} />
          </>
        }
      />
    </>
  );
};

export const getStaticPaths = makeEntityStaticPaths(config, ENTITY_LIST_TYPE);

export const getStaticProps = makeEntityStaticProps<BRCDataCatalogGenome>(
  config,
  ENTITY_LIST_TYPE,
  buildAssemblyPageMeta
);

export default Page;
