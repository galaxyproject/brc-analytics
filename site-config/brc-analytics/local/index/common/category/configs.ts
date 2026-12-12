import { type CategoryConfig } from "@databiosphere/findable-ui/lib/common/categories/config/types";
import {
  mapSelectCategoryValue,
  mapUnspecifiedCategoryValue,
} from "@repo/shared/utils/mapSelectCategoryValue";
import {
  BRC_DATA_CATALOG_CATEGORY_KEY,
  BRC_DATA_CATALOG_CATEGORY_LABEL,
} from "@site-config/brc-analytics/category";
import { mapPriority, mapPriorityPathogenName } from "./utils";

export const PRIORITY: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.PRIORITY,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.PRIORITY,
  mapSelectCategoryValue: mapSelectCategoryValue(mapPriority),
};

export const PRIORITY_PATHOGEN_NAME: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.PRIORITY_PATHOGEN_NAME,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.PRIORITY_PATHOGEN_NAME,
  mapSelectCategoryValue: mapSelectCategoryValue(mapPriorityPathogenName),
};

export const TAXONOMIC_LEVEL_CLASS: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_CLASS,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_CLASS,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_DOMAIN: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_DOMAIN,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_DOMAIN,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_FAMILY: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_FAMILY,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_FAMILY,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_GENUS: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_GENUS,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_GENUS,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_ISOLATE: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ISOLATE,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_ISOLATE,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_KINGDOM: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_KINGDOM,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_KINGDOM,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_ORDER: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_ORDER,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_ORDER,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_PHYLUM: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_PHYLUM,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_PHYLUM,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_REALM: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_REALM,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_REALM,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_SEROTYPE: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_SEROTYPE,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_SEROTYPE,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const TAXONOMIC_LEVEL_STRAIN: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.TAXONOMIC_LEVEL_STRAIN,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.TAXONOMIC_LEVEL_STRAIN,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};

export const ISOLATE_NAME: CategoryConfig = {
  key: BRC_DATA_CATALOG_CATEGORY_KEY.ISOLATE_NAME,
  label: BRC_DATA_CATALOG_CATEGORY_LABEL.ISOLATE_NAME,
  mapSelectCategoryValue: mapUnspecifiedCategoryValue,
};
