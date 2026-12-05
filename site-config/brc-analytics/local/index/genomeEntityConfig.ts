import { type BRCDataCatalogGenome } from "@brc/apis/assembly";
import { getGenomeId, getGenomeTitle } from "@brc/apis/utils";
import { AppStatusChip } from "@brc/components/AppStatusChip/appStatusChip";
import * as V from "@brc/viewModelBuilders/viewModelBuilders";
import { BasicCell } from "@databiosphere/findable-ui/lib/components/Table/components/TableCell/components/BasicCell/basicCell";
import { NTagCell } from "@databiosphere/findable-ui/lib/components/Table/components/TableCell/components/NTagCell/nTagCell";
import { StatusChipCell } from "@databiosphere/findable-ui/lib/components/Table/components/TableCell/components/StatusChipCell/statusChipCell";
import {
  type ComponentConfig,
  type ListConfig,
  SORT_DIRECTION,
} from "@databiosphere/findable-ui/lib/config/entities";
import { EXPLORE_MODE } from "@databiosphere/findable-ui/lib/hooks/useExploreMode/types";
import { FavoriteCell } from "@repo/shared/components/Favorites/components/FavoriteCell/favoriteCell";
import { AnalyzeGenome } from "@repo/shared/components/Table/components/TableCell/components/AnalyzeGenome/analyzeGenome";
import { LevelCell } from "@repo/shared/components/Table/components/TableCell/components/LevelCell/levelCell";
import { SpeciesCell } from "@repo/shared/components/Table/components/TableCell/components/SpeciesCell/speciesCell";
import { Tooltip } from "@repo/shared/components/Tooltip/tooltip";
import { type AppEntityConfig } from "@repo/shared/config/types";
import { ENTITY_TYPE } from "@repo/shared/providers/favorites/constants";
import {
  buildAccession,
  buildAnalyzeGenome,
  buildAnnotationStatus,
  buildAssemblyTaxonomicGroup,
  buildChromosomes,
  buildCoverage,
  buildGcPercent,
  buildGenomeTaxonomicLevelStrain,
  buildIsRef,
  buildLength,
  buildLevel,
  buildReleaseDate,
  buildReleaseDateTooltip,
  buildScaffoldCount,
  buildScaffoldL50,
  buildScaffoldN50,
  buildTaxonomicLevelClass,
  buildTaxonomicLevelDomain,
  buildTaxonomicLevelFamily,
  buildTaxonomicLevelGenus,
  buildTaxonomicLevelKingdom,
  buildTaxonomicLevelOrder,
  buildTaxonomicLevelPhylum,
  buildTaxonomyId,
} from "@repo/shared/viewModelBuilders/viewModelBuilders";
import {
  BRC_DATA_CATALOG_CATEGORY_KEY,
  BRC_DATA_CATALOG_CATEGORY_LABEL,
} from "@site-config/brc-analytics/category";
import { type ComponentProps } from "react";
import { CATEGORY_GROUPS } from "./common/category/categories";
import { COLUMN_REGISTRY } from "./common/column/columnRegistry";

/**
 * Builds props for the assembly save cell.
 * @param genome - Assembly.
 * @returns props for FavoriteCell.
 */
function buildAssemblyFavoriteCell(
  genome: BRCDataCatalogGenome
): ComponentProps<typeof FavoriteCell> {
  return { entityId: genome.accession, entityType: ENTITY_TYPE.ASSEMBLY };
}

/**
 * Entity config object responsible to config anything related to the /assemblies route.
 */
export const genomeEntityConfig: AppEntityConfig<BRCDataCatalogGenome> = {
  categoryGroupConfig: {
    categoryGroups: [
      {
        categoryConfigs: [
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_SPECIES,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_SPECIES,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_STRAIN,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_STRAIN,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_SEROTYPE,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_SEROTYPE,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ISOLATE,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_ISOLATE,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.OTHER_NAMES,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.OTHER_NAMES,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMY_ID,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMY_ID,
          },
        ],
        label: "Organism",
      },
      {
        categoryConfigs: [
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_GENUS,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_GENUS,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_FAMILY,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_FAMILY,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ORDER,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_ORDER,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_CLASS,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_CLASS,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_PHYLUM,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_PHYLUM,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_KINGDOM,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_KINGDOM,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_REALM,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_REALM,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_DOMAIN,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_DOMAIN,
          },
        ],
        label: "Taxonomic Lineage",
      },
      CATEGORY_GROUPS.PRIORITY_PATHOGENS,
      {
        categoryConfigs: [
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.ACCESSION,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.ACCESSION,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.IS_REF,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.IS_REF,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.LEVEL,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.LEVEL,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.COVERAGE,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.COVERAGE,
          },
          {
            key: BRC_DATA_CATALOG_CATEGORY_KEY.ANNOTATION_STATUS,
            label: BRC_DATA_CATALOG_CATEGORY_LABEL.ANNOTATION_STATUS,
          },
        ],
        label: "Assembly",
      },
    ],
    key: "assemblies",
  },
  detail: {
    detailOverviews: [],
    staticLoad: true,
    tabs: [],
  },
  exploreMode: EXPLORE_MODE.CS_FETCH_CS_FILTERING,
  getId: getGenomeId,
  getTitle: getGenomeTitle,
  label: "Assemblies",
  list: {
    columns: [
      {
        componentConfig: {
          component: FavoriteCell,
          viewBuilder: buildAssemblyFavoriteCell,
        } as ComponentConfig<typeof FavoriteCell, BRCDataCatalogGenome>,
        enableSorting: false,
        enableTableDownload: false,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.SAVED,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.SAVED,
        width: "48px",
      },
      {
        componentConfig: {
          component: AnalyzeGenome,
          viewBuilder: buildAnalyzeGenome,
        } as ComponentConfig<typeof AnalyzeGenome, BRCDataCatalogGenome>,
        enableSorting: false,
        enableTableDownload: false,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.ANALYZE_GENOME,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.ANALYZE_GENOME,
        width: "auto",
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomicLevelDomain,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_DOMAIN,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_DOMAIN,
        width: { max: "1fr", min: "160px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: V.buildTaxonomicLevelRealm,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_REALM,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_REALM,
        width: { max: "1fr", min: "160px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomicLevelKingdom,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_KINGDOM,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_KINGDOM,
        width: { max: "1fr", min: "160px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomicLevelPhylum,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_PHYLUM,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_PHYLUM,
        width: { max: "1fr", min: "200px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomicLevelClass,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_CLASS,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_CLASS,
        width: { max: "1fr", min: "200px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomicLevelOrder,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_ORDER,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ORDER,
        width: { max: "1fr", min: "212px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomicLevelFamily,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_FAMILY,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_FAMILY,
        width: { max: "1fr", min: "224px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomicLevelGenus,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_GENUS,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_GENUS,
        width: { max: "1fr", min: "212px" },
      },
      {
        columnPinned: true,
        componentConfig: {
          component: SpeciesCell,
          viewBuilder: V.buildGenomeSpecies,
        } as ComponentConfig<typeof SpeciesCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_SPECIES,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_SPECIES,
        width: { max: "1.5fr", min: "340px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildAccession,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.ACCESSION,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.ACCESSION,
        width: { max: "1fr", min: "164px" },
      },
      {
        componentConfig: {
          children: [
            {
              component: BasicCell,
              viewBuilder: buildReleaseDate,
            } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
          ],
          component: Tooltip,
          viewBuilder: buildReleaseDateTooltip,
          // The shared release-date builders take the site-neutral
          // AssemblyContract, which TS can't reconcile with this cast:
          // ComponentConfig's data type is invariant and the Tooltip viewBuilder
          // omits `children` (supplied above). Double cast is the repo's
          // escape-hatch for this findable-ui typing limitation.
        } as unknown as ComponentConfig<typeof Tooltip, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.RELEASE_DATE,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.RELEASE_DATE,
        width: { max: "1fr", min: "120px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildGenomeTaxonomicLevelStrain,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        enableHiding: false,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_STRAIN,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_STRAIN,
        width: { max: "0.5fr", min: "160px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: V.buildGenomeTaxonomicLevelSerotype,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        enableHiding: false,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_SEROTYPE,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_SEROTYPE,
        width: { max: "0.5fr", min: "160px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: V.buildGenomeTaxonomicLevelIsolate,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        enableHiding: false,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_ISOLATE,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ISOLATE,
        width: { max: "0.5fr", min: "160px" },
      },
      {
        componentConfig: {
          component: NTagCell,
          viewBuilder: V.buildOtherNames,
        } as ComponentConfig<typeof NTagCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.OTHER_NAMES,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.OTHER_NAMES,
        width: { max: "1fr", min: "160px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildTaxonomyId,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        enableHiding: false,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMY_ID,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMY_ID,
        width: { max: "0.5fr", min: "144px" },
      },
      {
        componentConfig: {
          component: NTagCell,
          viewBuilder: buildAssemblyTaxonomicGroup,
        } as ComponentConfig<typeof NTagCell, BRCDataCatalogGenome>,
        enableHiding: false,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_GROUP,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_GROUP,
        width: { max: "0.5fr", min: "142px" },
      },
      {
        componentConfig: {
          children: [
            {
              component: AppStatusChip,
              viewBuilder: V.buildPriorityPathogen,
            } as ComponentConfig<typeof AppStatusChip, BRCDataCatalogGenome>,
          ],
          component: Tooltip,
          viewBuilder: V.buildPriorityPathogenTooltip,
        } as ComponentConfig<typeof Tooltip, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.PRIORITY_PATHOGEN_NAME,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.PRIORITY_PATHOGEN_NAME,
        width: { max: "0.5fr", min: "142px" },
      },
      {
        componentConfig: {
          component: StatusChipCell,
          viewBuilder: buildIsRef,
        } as ComponentConfig<typeof StatusChipCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.IS_REF,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.IS_REF,
        width: { max: "0.5fr", min: "100px" },
      },
      {
        componentConfig: {
          component: LevelCell,
          viewBuilder: buildLevel,
        } as ComponentConfig<typeof LevelCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.LEVEL,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.LEVEL,
        width: { max: "0.5fr", min: "142px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildChromosomes,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.CHROMOSOMES,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.CHROMOSOMES,
        width: { max: "0.5fr", min: "142px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildLength,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.LENGTH,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.LENGTH,
        width: { max: "0.5fr", min: "132px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildScaffoldCount,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.SCAFFOLD_COUNT,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.SCAFFOLD_COUNT,
        width: { max: "0.5fr", min: "120px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildScaffoldN50,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.SCAFFOLD_N50,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.SCAFFOLD_N50,
        width: { max: "0.5fr", min: "120px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildScaffoldL50,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.SCAFFOLD_L50,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.SCAFFOLD_L50,
        width: { max: "0.5fr", min: "120px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildCoverage,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.COVERAGE,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.COVERAGE,
        width: { max: "0.5fr", min: "100px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildGcPercent,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.GC_PERCENT,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.GC_PERCENT,
        width: { max: "0.5fr", min: "100px" },
      },
      {
        componentConfig: {
          component: BasicCell,
          viewBuilder: buildAnnotationStatus,
        } as ComponentConfig<typeof BasicCell, BRCDataCatalogGenome>,
        header: BRC_DATA_CATALOG_CATEGORY_LABEL.ANNOTATION_STATUS,
        id: BRC_DATA_CATALOG_CATEGORY_KEY.ANNOTATION_STATUS,
        width: { max: "0.5fr", min: "180px" },
      },
      { ...COLUMN_REGISTRY.PRIORITY, enableHiding: false },
    ],
    tableOptions: {
      downloadFilename: "assemblies",
      enableTableDownload: true,
      initialState: {
        columnVisibility: {
          [BRC_DATA_CATALOG_CATEGORY_KEY.PRIORITY]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.PRIORITY_PATHOGEN_NAME]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_GROUP]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ISOLATE]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_SEROTYPE]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_STRAIN]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMY_ID]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_CLASS]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_FAMILY]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_GENUS]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_KINGDOM]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ORDER]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_PHYLUM]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_REALM]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_DOMAIN]: false,
          [BRC_DATA_CATALOG_CATEGORY_KEY.OTHER_NAMES]: false,
        },
        sorting: [
          {
            desc: SORT_DIRECTION.ASCENDING,
            id: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_SPECIES,
          },
        ],
      },
    },
  } as ListConfig<BRCDataCatalogGenome>,
  listView: {
    disablePagination: true,
  },
  route: "assemblies",
  staticLoadFile: "catalog/output/assemblies.json",
  ui: { title: "Assemblies" },
};
