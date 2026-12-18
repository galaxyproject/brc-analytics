import { ROUTES } from "@repo/shared/routes/constants";
import { expect, test } from "./utils/fixtures";

const ASSEMBLY = {
  description:
    "Genome assembly GCF_000002765.6 of Plasmodium falciparum, at complete genome level, with 14 chromosomes and 14 scaffolds, totaling 23,292,622 bp.",
  title: "Plasmodium falciparum (GCF_000002765.6) - BRC Analytics",
  url: `${ROUTES.GENOMES}/GCF_000002765_6`,
};

const PAGES = [
  { name: "About", url: "/about" },
  { name: "Learn", url: "/learn" },
  { name: "Organisms", url: ROUTES.ORGANISMS },
  { name: "Assemblies", url: ROUTES.GENOMES },
  { name: "Priority Pathogens", url: "/data/priority-pathogens" },
  { name: "Roadmap", url: "/roadmap" },
  { name: "Calendar", url: "/calendar" },
  { name: "Curated Datasets", url: "/data/curated-datasets" },
];

test.describe("BRC Analytics - UI Smoke Tests", () => {
  test("homepage should load", async ({ page }) => {
    await page.goto("/");

    // Page should have a title
    await expect(page).toHaveTitle(/BRC Analytics$/);
  });

  test("navigation should be present", async ({ page }) => {
    await page.goto("/");

    // Header should be visible
    const header = page.locator("header");
    await expect(header).toBeVisible();

    // Navigation should be visible
    const navigation = page.getByTestId("navigation");
    await expect(navigation).toBeVisible();
  });

  for (const { name, url } of PAGES) {
    test(`${name} page should load`, async ({ page }) => {
      await page.goto(url);

      // Page should have title
      await expect(page).toHaveTitle(/BRC Analytics$/);

      // Page should have content
      await expect(page.locator("main")).toBeVisible();

      // Page heading should be visible
      await expect(page.locator("h1").first()).toBeVisible();
    });
  }

  test("curated datasets page should state the inclusion criterion", async ({
    page,
  }) => {
    await page.goto("/data/curated-datasets");

    await expect(
      page.getByText(
        "Curated datasets are datasets produced from workflows using assemblies in the BRC Analytics catalog."
      )
    ).toBeVisible();
  });

  test("assembly page should have its own title and description", async ({
    page,
  }) => {
    await page.goto(ASSEMBLY.url);

    await expect(page).toHaveTitle(ASSEMBLY.title);
    await expect(page.locator('meta[name="description"]')).toHaveAttribute(
      "content",
      ASSEMBLY.description
    );
  });
});
