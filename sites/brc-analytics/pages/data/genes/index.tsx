import { BRC_PAGE_META } from "@brc/meta/constants";
import { GenesView } from "@brc/views/GenesView/genesView";
import { buildGenesQuery, parseGenesLimit } from "@brc/views/GenesView/utils";
import { useFeatureFlag } from "@databiosphere/findable-ui/lib/hooks/useFeatureFlag/useFeatureFlag";
import { FEATURE_FLAGS } from "@repo/shared/config/featureFlags";
import { useGeneCoverage } from "@repo/shared/hooks/useGeneCoverage";
import { useGeneSearch } from "@repo/shared/hooks/useGeneSearch";
import { type GeneSearchLimit } from "@repo/shared/services/genes/types";
import { type GetStaticProps } from "next";
import Error from "next/error";
import { useRouter } from "next/router";
import { type JSX } from "react";

const Page = (): JSX.Element => {
  const demoEnabled = useFeatureFlag(FEATURE_FLAGS.DEMO);
  const router = useRouter();
  const query =
    router.isReady && typeof router.query.q === "string"
      ? router.query.q.trim()
      : "";
  const limit = router.isReady ? parseGenesLimit(router.query) : null;
  const search = useGeneSearch(demoEnabled ? query : "", limit);
  const coverage = useGeneCoverage(demoEnabled);
  if (!demoEnabled) return <Error statusCode={404} />;
  // Each new search or limit is a history entry, so Back returns to the one
  // before; GenesView doesn't call onSearch for the search already shown.
  const push = (q: string, l: GeneSearchLimit | null): void => {
    router.push(
      { pathname: router.pathname, query: buildGenesQuery(q, l) },
      undefined,
      { shallow: true }
    );
  };
  return (
    <GenesView
      coverage={coverage}
      limit={limit}
      onLimit={(l): void => push(query, l)}
      onSearch={(q): void => push(q, limit)}
      query={query}
      search={search}
    />
  );
};

export const getStaticProps: GetStaticProps = () => {
  return {
    props: {
      ...BRC_PAGE_META.GENES,
    },
  };
};

export default Page;
