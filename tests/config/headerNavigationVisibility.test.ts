import { type Navigation } from "@databiosphere/findable-ui/lib/components/Layout/components/Header/common/entities";
import {
  getMenuNavigationLinks,
  getNavigationLinks,
} from "@databiosphere/findable-ui/lib/components/Layout/components/Header/common/utils";
import { type NavLinkItem } from "@databiosphere/findable-ui/lib/components/Layout/components/Header/components/Content/components/Navigation/navigation";
import { type BreakpointKey } from "@databiosphere/findable-ui/lib/hooks/useBreakpointHelper";
import { headerNavigation } from "@site-config/brc-analytics/local/navigation";

/** Links that stay in the header at every width the inline nav renders at. */
const PERSISTENT_LABELS = ["Assistant"];

/** Links that collapse into the "More" menu at `sm`. */
const COLLAPSED_LABELS = [
  "About",
  "Learn",
  "Data",
  "Workflows",
  "Priority Pathogens",
  "Tools",
];

/** Every primary link, in display order, at the widths none are collapsed. */
const PRIMARY_LABELS = [
  "About",
  "Learn",
  "Data",
  "Workflows",
  "Priority Pathogens",
  "Assistant",
  "Tools",
];

/** The "Data" menu's entries, in display order. */
const DATA_LINKS = [
  { label: "Species", url: "/data/organisms" },
  { label: "Assemblies", url: "/data/assemblies" },
  { label: "Genes", url: "/data/genes" },
  { label: "Curated Datasets", url: "/data/curated-datasets" },
];

const CASES: { breakpoint: BreakpointKey; labels: string[] }[] = [
  // Primary links collapse into "More", which also holds "Join Us" and
  // "Contact Us".
  { breakpoint: "sm", labels: [...PERSISTENT_LABELS, "More"] },
  // The primary links fit, but "Join Us" and "Contact Us" don't, so "More"
  // holds just those two.
  { breakpoint: "md", labels: [...PRIMARY_LABELS, "More"] },
  // Everything fits, so "More" goes and its two entries end the nav.
  { breakpoint: "lg", labels: [...PRIMARY_LABELS, "Join Us", "Contact Us"] },
];

/**
 * The centre navigation group, which is where the header's links live.
 * @returns Centre group links.
 */
function centreLinks(): NavLinkItem[] | undefined {
  return headerNavigation()[1];
}

/**
 * Resolves the "Data" menu's entries at a breakpoint: inline in the header at
 * `md` and `lg`, inside "More" at `sm`, and in the drawer at `xs`.
 * @param breakpoint - Breakpoint to resolve at.
 * @returns Data menu entries, in display order, or undefined when the menu is
 * missing.
 */
function dataLinks(
  breakpoint: BreakpointKey
): { label: string; url: string }[] | undefined {
  const links = getNavigationLinks(centreLinks(), breakpoint);
  const more = links.find((link) => link.label === "More");
  const data = [...links, ...(more?.menuItems ?? [])].find(
    (link) => link.label === "Data"
  );
  return data?.menuItems?.map(({ label, url }) => ({
    label: String(label),
    url,
  }));
}

/**
 * Resolves the labels the drawer lists at a breakpoint.
 * Mirrors the header, which filters each group for the current breakpoint
 * before the drawer flattens them.
 * @param breakpoint - Breakpoint to resolve at.
 * @returns Drawer labels, in display order.
 */
function drawerLabels(breakpoint: BreakpointKey): string[] {
  const [navL, navC, navR] = headerNavigation();
  const navigation: Navigation = [
    getNavigationLinks(navL, breakpoint),
    getNavigationLinks(navC, breakpoint),
    getNavigationLinks(navR, breakpoint),
  ];
  return getMenuNavigationLinks(navigation).map((link) => String(link.label));
}

/**
 * Resolves the labels the header shows at a breakpoint.
 * @param breakpoint - Breakpoint to resolve at.
 * @returns Visible labels, in display order.
 */
function visibleLabels(breakpoint: BreakpointKey): string[] {
  return getNavigationLinks(centreLinks(), breakpoint).map((link) =>
    String(link.label)
  );
}

describe("header navigation visibility", () => {
  // Resolved through findable-ui's own getNavigationLinks, so these assert what
  // the header renders rather than restating the config's visibility maps.
  test.each(CASES)(
    "shows the expected links at $breakpoint",
    ({ breakpoint, labels }) => {
      expect(visibleLabels(breakpoint)).toEqual(labels);
    }
  );

  test.each<BreakpointKey>(["xs", "sm", "md", "lg"])(
    "the Data menu lists the catalog pages at %s",
    (breakpoint) => {
      expect(dataLinks(breakpoint)).toEqual(DATA_LINKS);
    }
  );

  test("the collapsed links, Join Us and Contact Us are reachable through More at sm", () => {
    const more = getNavigationLinks(centreLinks(), "sm").find(
      (link) => link.label === "More"
    );

    expect(more?.menuItems?.map((item) => String(item.label))).toEqual([
      ...COLLAPSED_LABELS,
      "Join Us",
      "Contact Us",
    ]);
  });

  test("More holds only Join Us and Contact Us at md", () => {
    // The primary links are inline at md, so More must not repeat them.
    const more = getNavigationLinks(centreLinks(), "md").find(
      (link) => link.label === "More"
    );

    expect(more?.menuItems?.map((item) => String(item.label))).toEqual([
      "Join Us",
      "Contact Us",
    ]);
  });

  test("the drawer lists the primary links and Contact Us at xs, and no More menu", () => {
    // The inline nav does not render at xs, so this is the only surface there.
    // Nothing is collapsed, so "More" must not appear alongside the links it
    // would otherwise hold, and the drawer renders its own socials row in place
    // of "Join Us".
    expect(drawerLabels("xs")).toEqual([...PRIMARY_LABELS, "Contact Us"]);
  });

  test("flattening the sm navigation yields the collapsed link set", () => {
    // Coverage of the flattening itself, not of a rendered surface: the drawer
    // is bound to the widths below the inline nav, so it never renders at sm.
    expect(drawerLabels("sm")).toEqual([...PERSISTENT_LABELS, "More"]);
  });
});
