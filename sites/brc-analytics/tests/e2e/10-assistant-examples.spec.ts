import { type Page } from "@playwright/test";
import type {
  AnalysisSchema,
  AssistantChatResponse,
  SchemaFieldState,
} from "@repo/shared/services/api-client/types";
import { expect, test } from "./utils/fixtures";

const ASSISTANT_URL = "/assistant";

const CATEGORIES = ["Assemblies", "Workflows"];

const EXAMPLE_CATEGORY = "Assemblies";

const EXAMPLE_QUESTION = "What assemblies do you have for Plasmodium vivax?";

const REPLY = "Here are the Plasmodium vivax assemblies.";

const WELCOME_TEXT = "Welcome! I can help";

const EMPTY: SchemaFieldState = { detail: null, status: "empty", value: null };

const EMPTY_SCHEMA: AnalysisSchema = {
  analysis_type: EMPTY,
  assembly: EMPTY,
  data_characteristics: EMPTY,
  data_source: EMPTY,
  gene_annotation: EMPTY,
  organism: EMPTY,
  workflow: EMPTY,
};

// A reply to the example question, with nothing set up yet.
const EXAMPLE_REPLY: AssistantChatResponse = {
  handoff_url: null,
  is_complete: false,
  reply: REPLY,
  saved: false,
  saved_analysis_id: null,
  schema_state: EMPTY_SCHEMA,
  session_id: "e2e-session",
  suggestions: [],
};

/**
 * Stands in for the backend, which this suite doesn't run: the assistant
 * replies to any message, and every other call is refused, as for a
 * signed-out user.
 * @param page - The Playwright page.
 */
async function mockBackend(page: Page): Promise<void> {
  await page.route("**/api/v1/**", (route) =>
    route.fulfill({ json: { detail: "Not authenticated" }, status: 401 })
  );
  await page.route("**/api/v1/assistant/info", (route) =>
    route.fulfill({ json: { available: true } })
  );
  await page.route("**/api/v1/assistant/chat", (route) =>
    route.fulfill({ json: EXAMPLE_REPLY })
  );
}

test.describe("BRC Analytics - Assistant, example questions", () => {
  test.beforeEach(async ({ page }) => {
    await mockBackend(page);
    await page.goto(ASSISTANT_URL);
  });

  test("offers the example question dropdowns in a new conversation", async ({
    page,
  }) => {
    for (const category of CATEGORIES) {
      await expect(page.getByRole("button", { name: category })).toBeVisible();
    }
  });

  test("sends a chosen example as the first message, and the dropdowns go", async ({
    page,
  }) => {
    // Retried until the page has hydrated: a chip clicked before then opens
    // nothing.
    await expect(async () => {
      await page.getByRole("button", { name: EXAMPLE_CATEGORY }).click();
      await expect(
        page.getByRole("menuitem", { name: EXAMPLE_QUESTION })
      ).toBeVisible({ timeout: 1000 });
    }).toPass();

    await page.getByRole("menuitem", { name: EXAMPLE_QUESTION }).click();

    const log = page.getByRole("log");
    await expect(log.getByText(EXAMPLE_QUESTION)).toBeVisible();
    await expect(log.getByText(REPLY)).toBeVisible();
    for (const category of CATEGORIES) {
      await expect(page.getByRole("button", { name: category })).toHaveCount(0);
    }
  });
});

test.describe("BRC Analytics - Assistant, before its JavaScript runs", () => {
  // What a visitor sees first, before the page can know whether a stored
  // session, a handed-over question or a Logan job is about to load.
  test.use({ javaScriptEnabled: false });

  test("shows no welcome text or example question dropdowns", async ({
    page,
  }) => {
    await page.goto(ASSISTANT_URL);

    // The page has loaded: the composer is part of the static HTML.
    await expect(page.getByRole("textbox")).toBeVisible();
    await expect(page.getByText(WELCOME_TEXT)).toHaveCount(0);
    for (const category of CATEGORIES) {
      await expect(page.getByRole("button", { name: category })).toHaveCount(0);
    }
  });
});
