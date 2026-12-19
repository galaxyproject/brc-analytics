import { SENT_SEARCH_PARAMS } from "@repo/shared/components/LoganSearch/constants";
import { type ParsedUrlQuery } from "querystring";

/**
 * The gene a Logan Search link is for. A link that also names a search already
 * sent shows that search instead, which doesn't need the gene to load.
 * @param query - The page's URL parameters.
 * @returns The gene's UID, or undefined.
 */
export function getGeneUid(query: ParsedUrlQuery): string | undefined {
  if (Object.values(SENT_SEARCH_PARAMS).some((param) => query[param]))
    return undefined;
  return typeof query.gene === "string" ? query.gene : undefined;
}
