import { type Locator, type Page } from "@playwright/test";
import type {
  AssistantChatResponse,
  SchemaFieldState,
} from "@repo/shared/services/api-client/types";
import { CONTINUE_LABEL } from "@repo/shared/views/AssistantView/components/AnalysisSetup/components/Action/constants";
import {
  HEADING as COMPLETION_HEADING,
  VIEW_SETUP_LABEL,
} from "@repo/shared/views/AssistantView/components/Conversation/components/Completion/constants";
import {
  ARIA_LABEL,
  MAX_ROWS,
  REPLY_PLACEHOLDER,
  SUGGESTIONS_OPEN_PLACEHOLDER,
} from "@repo/shared/views/AssistantView/components/Conversation/components/Composer/constants";
import {
  SKIP_LABEL,
  ARIA_LABEL as SUGGESTION_INPUT_ARIA_LABEL,
} from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/components/SuggestionInput/constants";
import { HEADING as SUGGESTIONS_HEADING } from "@repo/shared/views/AssistantView/components/Conversation/components/Suggestions/constants";
import { TABS_LABEL } from "@repo/shared/views/AssistantView/components/Layout/constants";
import { expect, test } from "./utils/fixtures";

const ASSISTANT_URL = "/assistant";

const QUESTION = "Haploid variant calling on Plasmodium vivax";

const REPLY = "Your analysis is set up.";

// Short enough to fit on one line of the composer, and of the narrower
// "Type something else..." field, at a phone's width.
const SHORT_LINE = "Plasmodium";

const FILLED: SchemaFieldState = {
  detail: null,
  status: "filled",
  value: "Set",
};

// A reply that completes the analysis setup. The assistant usually offers no
// suggestions once the setup is complete: the Continue button handles the
// handoff.
const COMPLETE_REPLY: AssistantChatResponse = {
  handoff_url: "/data/assemblies/GCF_000002415_2/analyze",
  is_complete: true,
  reply: REPLY,
  saved: false,
  saved_analysis_id: null,
  schema_state: {
    analysis_type: FILLED,
    assembly: FILLED,
    data_characteristics: FILLED,
    data_source: FILLED,
    gene_annotation: FILLED,
    organism: FILLED,
    workflow: FILLED,
  },
  session_id: "e2e-session",
  suggestions: [],
};

// A completed reply that still carries a suggestion, as the backend's fallback
// ("What's next?") can: the completion block must still replace it on a phone.
const COMPLETE_REPLY_WITH_SUGGESTION: AssistantChatResponse = {
  ...COMPLETE_REPLY,
  suggestions: [{ label: "What's next?", message: "What's next?" }],
};

const SUGGESTION_LABEL = "Use public reads from ENA";

// A reply that asks a question, offering suggested answers, before the setup
// is complete.
const QUESTION_REPLY: AssistantChatResponse = {
  ...COMPLETE_REPLY,
  handoff_url: null,
  is_complete: false,
  reply: "Where will your reads come from?",
  suggestions: [{ label: SUGGESTION_LABEL, message: SUGGESTION_LABEL }],
};

/**
 * Reads an element's height.
 * @param locator - The element.
 * @returns Its rendered height, in pixels.
 */
async function getHeight(locator: Locator): Promise<number> {
  return locator.evaluate((element) => element.getBoundingClientRect().height);
}

/**
 * Counts the lines of text a field shows.
 * @param field - The field's textarea.
 * @returns Its content height divided by its line height, rounded to a whole
 * line.
 */
async function getLineCount(field: Locator): Promise<number> {
  return field.evaluate((element) => {
    const style = getComputedStyle(element);
    const contentHeight =
      element.clientHeight -
      parseFloat(style.paddingTop) -
      parseFloat(style.paddingBottom);
    return Math.round(contentHeight / parseFloat(style.lineHeight));
  });
}

/**
 * Reads the page's scroll padding, which focus and scrolling into view stop
 * below.
 * @param page - The Playwright page.
 * @returns The html element's computed `scroll-padding-top`, in pixels.
 */
async function getScrollPaddingTop(page: Page): Promise<number> {
  return page.evaluate(() =>
    parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop)
  );
}

/**
 * Reads how far the page is scrolled.
 * @param page - The Playwright page.
 * @returns The window's vertical scroll position, in pixels.
 */
async function getScrollY(page: Page): Promise<number> {
  return page.evaluate(() => window.scrollY);
}

/**
 * Scrolls the page to the bottom.
 * @param page - The Playwright page.
 */
async function scrollToBottom(page: Page): Promise<void> {
  await page.evaluate(() =>
    window.scrollTo(0, document.documentElement.scrollHeight)
  );
}

/**
 * Stands in for the backend, which this suite doesn't run: the assistant
 * completes the setup on the first message, and every other call is refused,
 * as for a signed-out user.
 * @param page - The Playwright page.
 * @param reply - The reply that completes the setup.
 */
async function mockBackend(
  page: Page,
  reply: AssistantChatResponse
): Promise<void> {
  await page.route("**/api/v1/**", (route) =>
    route.fulfill({ json: { detail: "Not authenticated" }, status: 401 })
  );
  await page.route("**/api/v1/assistant/info", (route) =>
    route.fulfill({ json: { available: true } })
  );
  await page.route("**/api/v1/assistant/chat", (route) =>
    route.fulfill({ json: reply })
  );
}

/**
 * Finds the composer's field.
 * @param page - The Playwright page.
 * @returns The composer's field.
 */
function getComposer(page: Page): Locator {
  return page.getByRole("textbox", { name: ARIA_LABEL.INPUT });
}

/**
 * Opens the assistant and asks a question, from the composer.
 * @param page - The Playwright page.
 * @param reply - The assistant's reply; by default, one that completes the
 * setup.
 */
async function ask(
  page: Page,
  reply: AssistantChatResponse = COMPLETE_REPLY
): Promise<void> {
  await mockBackend(page, reply);
  await page.goto(ASSISTANT_URL);
  const field = getComposer(page);
  // Waited for before typing: the send button enables only once React has read
  // the typed value, so it reports that the page has hydrated.
  await field.fill(QUESTION);
  await expect(
    page.getByRole("button", { name: ARIA_LABEL.SUBMIT })
  ).toBeEnabled();
  await field.press("Enter");
  await expect(page.getByText(reply.reply)).toBeVisible();
}

/**
 * Opens the assistant and waits until the pinned tab bar's height
 * reaches the page's scroll padding, which happens once it is measured.
 * @param page - The Playwright page.
 * @returns The pinned tab bar.
 */
async function openWithPinnedTabBar(page: Page): Promise<Locator> {
  await mockBackend(page, COMPLETE_REPLY);
  await page.goto(ASSISTANT_URL);
  const tabBar = page
    .locator(":has(> .MuiTabs-root)")
    .filter({ has: page.getByRole("tablist", { name: TABS_LABEL }) });
  const header = page.locator("header");
  await expect
    .poll(
      async () =>
        (await getScrollPaddingTop(page)) -
        (await getHeight(header)) -
        (await getHeight(tabBar))
    )
    .toBeCloseTo(0, 0);
  return tabBar;
}

test.describe("BRC Analytics - Assistant, completed setup", () => {
  test.describe("on a phone", () => {
    test.use({ viewport: { height: 852, width: 393 } });

    test("offers the handoff in the chat in place of the suggestions", async ({
      page,
    }) => {
      await ask(page, COMPLETE_REPLY_WITH_SUGGESTION);
      await expect(
        page.getByRole("heading", { name: COMPLETION_HEADING })
      ).toBeVisible();
      await expect(
        page.getByRole("heading", { name: SUGGESTIONS_HEADING })
      ).toBeHidden();
      // The card is hidden there, so the composer stays.
      await expect(getComposer(page)).toBeVisible();
    });

    test("shows the setup tab from 'View analysis setup'", async ({ page }) => {
      await ask(page);
      await page.getByRole("button", { name: VIEW_SETUP_LABEL }).click();
      await expect(
        page.getByRole("tab", { name: /Setup/, selected: true })
      ).toBeVisible();
    });
  });

  test.describe("on a desktop", () => {
    test.use({ viewport: { height: 900, width: 1440 } });

    // The setup panel, with its own handoff, is alongside the chat there.
    test("leaves the handoff to the setup panel, with no suggestions", async ({
      page,
    }) => {
      await ask(page);
      await expect(
        page.getByRole("button", { name: CONTINUE_LABEL })
      ).toBeVisible();
      await expect(
        page.getByRole("heading", { name: SUGGESTIONS_HEADING })
      ).toBeHidden();
      await expect(
        page.getByRole("heading", { name: COMPLETION_HEADING })
      ).toBeHidden();
    });

    // Only narrow screens offer the handoff in the chat in place of the card.
    test("keeps the suggestions card when the reply brings suggestions", async ({
      page,
    }) => {
      await ask(page, COMPLETE_REPLY_WITH_SUGGESTION);
      await expect(
        page.getByRole("heading", { name: SUGGESTIONS_HEADING })
      ).toBeVisible();
      await expect(
        page.getByRole("heading", { name: COMPLETION_HEADING })
      ).toBeHidden();
    });
  });
});

test.describe("BRC Analytics - Assistant, composer", () => {
  test.describe("on a phone", () => {
    test.use({ viewport: { height: 844, width: 390 } });

    test("is one line high when empty and grows to four lines", async ({
      page,
    }) => {
      await mockBackend(page, COMPLETE_REPLY);
      await page.goto(ASSISTANT_URL);
      const field = page.getByRole("textbox", { name: ARIA_LABEL.INPUT });
      const sendButton = page.getByRole("button", { name: ARIA_LABEL.SUBMIT });
      // Waited for before measuring: the send button enables only once React
      // has read the typed value, so it reports that the page has hydrated
      // and MUI has sized the field.
      await field.fill(QUESTION);
      await expect(sendButton).toBeEnabled();

      // The opening placeholder is too long for one line at this width.
      await field.fill("");
      await expect.poll(() => getLineCount(field)).toBe(1);
      // The send button sits beside the field, not on a row below it.
      const fieldBox = await field.boundingBox();
      const sendButtonBox = await sendButton.boundingBox();
      expect(sendButtonBox?.y).toBeLessThan(
        (fieldBox?.y ?? 0) + (fieldBox?.height ?? 0)
      );

      await field.fill(SHORT_LINE);
      await expect.poll(() => getLineCount(field)).toBe(1);
      await field.press("Shift+Enter");
      await field.pressSequentially(SHORT_LINE);
      await expect.poll(() => getLineCount(field)).toBe(2);

      // Writes past four lines, so the field has to scroll.
      for (let line = 0; line < MAX_ROWS.WRITING; line++) {
        await field.press("Shift+Enter");
        await field.pressSequentially(SHORT_LINE);
      }
      await expect.poll(() => getLineCount(field)).toBe(MAX_ROWS.WRITING);
      expect(
        await field.evaluate(
          (element) => element.scrollHeight > element.clientHeight
        )
      ).toBe(true);
    });
  });
});

test.describe("BRC Analytics - Assistant, suggestions card", () => {
  test.describe("on a phone", () => {
    test.use({ viewport: { height: 852, width: 393 } });

    test("shows the composer under the card, as the other way to answer", async ({
      page,
    }) => {
      await ask(page, QUESTION_REPLY);
      await expect(
        page.getByRole("heading", { name: SUGGESTIONS_HEADING })
      ).toBeVisible();
      await expect(getComposer(page)).toBeVisible();
      await expect(getComposer(page)).toHaveAttribute(
        "placeholder",
        SUGGESTIONS_OPEN_PLACEHOLDER
      );
    });

    test("has a 'Type something else...' field that starts one line high and grows to four lines", async ({
      page,
    }) => {
      await ask(page, QUESTION_REPLY);
      const field = page.getByRole("textbox", {
        name: SUGGESTION_INPUT_ARIA_LABEL.INPUT,
      });
      await expect.poll(() => getLineCount(field)).toBe(1);

      await field.fill(SHORT_LINE);
      await expect.poll(() => getLineCount(field)).toBe(1);
      await field.press("Shift+Enter");
      await field.pressSequentially(SHORT_LINE);
      await expect.poll(() => getLineCount(field)).toBe(2);

      // Writes past four lines, so the field has to scroll.
      for (let line = 0; line < MAX_ROWS.WRITING; line++) {
        await field.press("Shift+Enter");
        await field.pressSequentially(SHORT_LINE);
      }
      await expect.poll(() => getLineCount(field)).toBe(MAX_ROWS.WRITING);
      expect(
        await field.evaluate(
          (element) => element.scrollHeight > element.clientHeight
        )
      ).toBe(true);
      // The send button stays beside the field, not on a row below it.
      const fieldBox = await field.boundingBox();
      const sendButtonBox = await page
        .getByRole("button", { name: SUGGESTION_INPUT_ARIA_LABEL.SUBMIT })
        .boundingBox();
      expect(sendButtonBox?.x).toBeGreaterThanOrEqual(
        (fieldBox?.x ?? 0) + (fieldBox?.width ?? 0)
      );
      expect(sendButtonBox?.y).toBeLessThan(
        (fieldBox?.y ?? 0) + (fieldBox?.height ?? 0)
      );
    });
  });

  test.describe("on a desktop", () => {
    test.use({ viewport: { height: 900, width: 1440 } });

    test("leaves a draft in the composer, and focus on it, when the card opens", async ({
      page,
    }) => {
      const draft = "Show RNA-Seq workflows";
      await mockBackend(page, QUESTION_REPLY);
      await page.goto(ASSISTANT_URL);
      const composer = getComposer(page);
      await composer.fill(QUESTION);
      await expect(
        page.getByRole("button", { name: ARIA_LABEL.SUBMIT })
      ).toBeEnabled();
      let release = (): void => undefined;
      const released = new Promise<void>((resolve) => (release = resolve));
      await page.route("**/api/v1/assistant/chat", async (route) => {
        await released;
        await route.fulfill({ json: QUESTION_REPLY });
      });
      await composer.press("Enter");
      await composer.fill(draft);
      release();
      await expect(
        page.getByRole("heading", { name: SUGGESTIONS_HEADING })
      ).toBeVisible();
      await expect(composer).toHaveValue(draft);
      await expect(composer).toBeFocused();
    });

    test("closes the card from Skip, and focuses the composer", async ({
      page,
    }) => {
      await ask(page, QUESTION_REPLY);
      await page.getByRole("button", { name: SKIP_LABEL }).click();
      await expect(
        page.getByRole("heading", { name: SUGGESTIONS_HEADING })
      ).toBeHidden();
      await expect(getComposer(page)).toBeFocused();
      await expect(getComposer(page)).toHaveAttribute(
        "placeholder",
        REPLY_PLACEHOLDER
      );
    });

    test("swaps Skip for a send button while 'Type something else...' holds text, and sends from it", async ({
      page,
    }) => {
      const answer = "My own reads";
      await ask(page, QUESTION_REPLY);
      const field = page.getByRole("textbox", {
        name: SUGGESTION_INPUT_ARIA_LABEL.INPUT,
      });
      await field.fill(answer);
      await expect(page.getByRole("button", { name: SKIP_LABEL })).toBeHidden();
      await expect(
        page.getByRole("button", { name: SUGGESTION_INPUT_ARIA_LABEL.SUBMIT })
      ).toBeVisible();
      await field.press("Enter");
      await expect(page.getByText(answer)).toBeVisible();
      await expect(getComposer(page)).toBeFocused();
    });

    // Until the reply arrives, the card's suggestions belong to the question
    // it answered.
    test("hides the card, but not the composer, while the assistant replies to it", async ({
      page,
    }) => {
      await ask(page, QUESTION_REPLY);
      let release = (): void => undefined;
      const released = new Promise<void>((resolve) => (release = resolve));
      await page.route("**/api/v1/assistant/chat", async (route) => {
        await released;
        await route.fulfill({ json: QUESTION_REPLY });
      });
      await page.getByRole("button", { name: SUGGESTION_LABEL }).click();
      await expect(
        page.getByRole("heading", { name: SUGGESTIONS_HEADING })
      ).toBeHidden();
      await expect(getComposer(page)).toBeVisible();
      await expect(getComposer(page)).toHaveAttribute(
        "placeholder",
        REPLY_PLACEHOLDER
      );
      release();
    });
  });
});

test.describe("BRC Analytics - Assistant, pinned tab bar", () => {
  test.describe("on a phone", () => {
    test.use({ viewport: { height: 500, width: 390 } });

    test("keeps a focused control below the tab bar", async ({ page }) => {
      const tabBar = await openWithPinnedTabBar(page);
      await page.getByRole("tab", { name: /History/ }).click();
      const signIn = page
        .getByRole("tabpanel", { name: /History/ })
        .getByRole("button", { name: "Sign in" });
      await scrollToBottom(page);
      await signIn.focus();
      const tabBarBox = await tabBar.boundingBox();
      const signInBox = await signIn.boundingBox();
      expect(signInBox?.y).toBeGreaterThanOrEqual(
        (tabBarBox?.y ?? 0) + (tabBarBox?.height ?? 0) - 1
      );
    });

    // A tab is always in view, so focusing one shouldn't scroll the page,
    // although it sits inside the page's scroll padding.
    test("doesn't scroll the page when a tab takes focus", async ({ page }) => {
      await openWithPinnedTabBar(page);
      const historyTab = page.getByRole("tab", { name: /History/ });
      await historyTab.click();
      const historyPanel = page.getByRole("tabpanel", { name: /History/ });
      // The sign-in prompt renders once auth resolves; waited for so the
      // column's height is settled before scrolling.
      await expect(
        historyPanel.getByRole("button", { name: "Sign in" })
      ).toBeVisible();
      // Focused before scrolling, since focusing it scrolls it into view.
      await historyPanel.getByRole("button", { name: "New analysis" }).focus();
      await scrollToBottom(page);
      const scrollY = await getScrollY(page);
      expect(scrollY).toBeGreaterThan(0);

      // The column's first control: Shift+Tab moves focus to the History tab.
      await page.keyboard.press("Shift+Tab");
      await expect(historyTab).toBeFocused();
      expect(await getScrollY(page)).toBe(scrollY);

      // Arrow keys move focus between the tabs.
      await page.keyboard.press("ArrowRight");
      await expect(page.getByRole("tab", { name: /Chat/ })).toBeFocused();
      expect(await getScrollY(page)).toBe(scrollY);
    });
  });

  test.describe("on a desktop", () => {
    test.use({ viewport: { height: 900, width: 1440 } });

    // The tab bar is hidden there, so only the header pads the page.
    test("keeps the header's scroll padding", async ({ page }) => {
      await mockBackend(page, COMPLETE_REPLY);
      await page.goto(ASSISTANT_URL);
      await expect(
        page.getByRole("tablist", { name: TABS_LABEL })
      ).toBeHidden();
      expect(await getScrollPaddingTop(page)).toBeCloseTo(
        await getHeight(page.locator("header")),
        0
      );
    });
  });
});
