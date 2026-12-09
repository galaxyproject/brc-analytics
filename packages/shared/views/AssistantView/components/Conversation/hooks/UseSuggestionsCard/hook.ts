import {
  BREAKPOINT_FN_NAME,
  useBreakpointHelper,
} from "@databiosphere/findable-ui/lib/hooks/useBreakpointHelper";
import type { SuggestionChip } from "@repo/shared/services/api-client/types";
import { useCallback, useState } from "react";
import { flushSync } from "react-dom";
import type { UseSuggestionsCard } from "./types";
import { isSuggestionsCardOpen } from "./utils";

/**
 * Tracks whether the suggestions card is open. While it is, the card is the
 * only input; skipping it closes it for the current reply and moves focus to
 * the composer, which shows again in its place. On narrow screens, once the
 * setup is complete, the chat offers the handoff instead, so the card stays
 * closed.
 * @param suggestions - Suggested next steps.
 * @param isSetupComplete - Whether the setup is complete and ready to hand off.
 * @param onFocusComposer - Moves focus to the composer.
 * @returns Whether the card is open, and a handler that skips it.
 */
export const useSuggestionsCard = (
  suggestions: SuggestionChip[],
  isSetupComplete: boolean,
  onFocusComposer: () => void
): UseSuggestionsCard => {
  const isNarrow = useBreakpointHelper(BREAKPOINT_FN_NAME.DOWN, "md");
  const [skipped, setSkipped] = useState<SuggestionChip[] | null>(null);

  const onSkip = useCallback((): void => {
    // The composer is hidden until this render commits, and a hidden field
    // can't take focus.
    flushSync(() => setSkipped(suggestions));
    onFocusComposer();
  }, [onFocusComposer, suggestions]);

  return {
    isOpen: isSuggestionsCardOpen(
      suggestions,
      skipped,
      isNarrow && isSetupComplete
    ),
    onSkip,
  };
};
