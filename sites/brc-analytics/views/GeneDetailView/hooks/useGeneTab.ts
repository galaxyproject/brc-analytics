import {
  type GeneTab,
  type GeneTabState,
} from "@brc/views/GeneDetailView/types";
import {
  getActiveTab,
  rethrowUnlessCancelled,
} from "@brc/views/GeneDetailView/utils";
import { useHash } from "@databiosphere/findable-ui/lib/components/Layout/components/Outline/hooks/UseHash/hook";
import { useRouter } from "next/router";
import { useRef, useState } from "react";

/**
 * The tab the gene page shows, and a function to choose another.
 * The tab follows the URL hash, as on the back button. Next writes the new
 * hash with no hashchange event, so the page sees it only when Next renders
 * the navigation. A chosen tab therefore shows at once, until the last
 * navigation asked for is done; the tabs ignore a click on the tab they show
 * as selected, so a quick second click would otherwise be lost.
 * @param tabs - The gene's tabs.
 * @returns The tab shown, and a function that navigates to a tab.
 */
export function useGeneTab(tabs: GeneTab[]): GeneTabState {
  const { push } = useRouter();
  const hashTab = getActiveTab(useHash().hash, tabs);
  const [chosenTab, setChosenTab] = useState<GeneTab | null>(null);
  const lastNavigation = useRef(0);

  const selectTab = (tab: GeneTab): void => {
    const navigation = ++lastNavigation.current;
    setChosenTab(tab);
    // Next's router, not the History API, so Next records the history entry
    // and renders the gene page again when the back button returns to it.
    push(`#${tab}`, undefined, { scroll: false }).then(() => {
      if (navigation === lastNavigation.current) setChosenTab(null);
    }, rethrowUnlessCancelled);
  };

  return { selectTab, tab: chosenTab ?? hashTab };
}
