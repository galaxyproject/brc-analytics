import { ROUTES } from "@brc/routes/constants";
import { type NavLinkItem } from "@databiosphere/findable-ui/lib/components/Layout/components/Header/components/Content/components/Navigation/navigation";
import { headerNavigation } from "@site-config/brc-analytics/local/navigation";

/**
 * Flattens a navigation link's URL together with the URLs nested in its menu.
 * @param link - Navigation link.
 * @returns The link's URL followed by its menu items' URLs, in display order.
 */
function flattenUrls(link: NavLinkItem): string[] {
  return [link.url, ...(link.menuItems ?? []).flatMap(flattenUrls)];
}

/**
 * Every header link URL the config declares, flattened across nav groups and
 * the menus nested within them.
 * @returns Link URLs in display order.
 */
function headerUrls(): string[] {
  return headerNavigation().flatMap((group) =>
    (group ?? []).flatMap(flattenUrls)
  );
}

describe("Logan Search in the header", () => {
  test("no header link points to the Logan Search page", () => {
    // Tools lists the external Logan Search site; the in-app page has no
    // header entry of its own.
    expect(headerUrls()).not.toContain(ROUTES.LOGAN_SEARCH);
  });

  test("the Tools menu lists Logan Search", () => {
    const tools = headerNavigation()
      .flatMap((group) => group ?? [])
      .filter((link) => link.label === "Tools");

    expect(tools.length).toBeGreaterThan(0);
    for (const link of tools) {
      expect(link.menuItems?.map((item) => item.label)).toContain(
        "Logan Search"
      );
    }
  });

  test("the route constant is the page's path", () => {
    expect(ROUTES.LOGAN_SEARCH).toBe("/logan-search");
  });
});
