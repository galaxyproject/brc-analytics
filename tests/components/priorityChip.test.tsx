import { PALETTE } from "@databiosphere/findable-ui/lib/styles/common/constants/palette";
import { PRIORITY_CHIP_COLOR } from "@repo/shared/components/PriorityChip/constants";
import { PriorityChip } from "@repo/shared/components/PriorityChip/priorityChip";
import "@testing-library/jest-dom";
import { render, screen } from "@testing-library/react";

/**
 * Returns the values a property takes in the stylesheet rules that match the element. jsdom keeps emotion's rules but
 * does not compute `var()` values, so a computed style can't show a palette colour.
 * @param element - Element the rules must match.
 * @param property - CSS property, e.g. "background-color".
 * @returns The property's values, in stylesheet order.
 */
function getRuleValues(element: HTMLElement, property: string): string[] {
  return Array.from(document.styleSheets)
    .flatMap((sheet) => Array.from(sheet.cssRules))
    .filter((rule): rule is CSSStyleRule => rule instanceof CSSStyleRule)
    .filter((rule) => element.matches(rule.selectorText))
    .map((rule) => rule.style.getPropertyValue(property))
    .filter(Boolean);
}

function renderChip(
  color: (typeof PRIORITY_CHIP_COLOR)[keyof typeof PRIORITY_CHIP_COLOR]
): HTMLElement {
  render(<PriorityChip color={color} label="Label" />);
  const chip = screen.getByText("Label").parentElement;
  if (!chip) throw new Error("Chip root not found");
  return chip;
}

describe("PriorityChip", () => {
  it("draws alert on the default chip with the alert colours", () => {
    const chip = renderChip(PRIORITY_CHIP_COLOR.ALERT);
    expect(chip).toHaveClass("MuiChip-colorDefault", PRIORITY_CHIP_COLOR.ALERT);
    expect(getRuleValues(chip, "background-color")).toContain(
      PALETTE.ALERT_LIGHT
    );
    expect(getRuleValues(chip, "color")).toContain(PALETTE.WARNING_MAIN);
  });

  it("draws none on the default chip with a transparent background", () => {
    const chip = renderChip(PRIORITY_CHIP_COLOR.NONE);
    expect(chip).toHaveClass("MuiChip-colorDefault", PRIORITY_CHIP_COLOR.NONE);
    expect(getRuleValues(chip, "background-color")).toContain("transparent");
    expect(getRuleValues(chip, "color")).toContain(PALETTE.INK_MAIN);
  });

  it("draws a status chip colour with no priority class", () => {
    const chip = renderChip(PRIORITY_CHIP_COLOR.SUCCESS);
    expect(chip).toHaveClass("MuiChip-colorSuccess");
    expect(chip).not.toHaveClass(
      PRIORITY_CHIP_COLOR.ALERT,
      PRIORITY_CHIP_COLOR.NONE
    );
  });
});
