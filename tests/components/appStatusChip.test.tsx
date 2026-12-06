import { AppStatusChip } from "@brc/components/AppStatusChip/appStatusChip";
import { PRIORITY_CHIP_COLOR } from "@repo/shared/components/PriorityChip/constants";
import "@testing-library/jest-dom";
import { fireEvent, render, screen } from "@testing-library/react";

describe("AppStatusChip", () => {
  it("is a focusable button that Enter activates when it has an onClick", () => {
    const onClick = jest.fn();
    render(
      <AppStatusChip
        color={PRIORITY_CHIP_COLOR.CAUTION}
        label="Paramyxoviridae"
        onClick={onClick}
      />
    );
    const chip = screen.getByRole("button", { name: "Paramyxoviridae" });
    expect(chip).toHaveAttribute("tabindex", "0");
    fireEvent.keyDown(chip, { key: "Enter" });
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("is not a button and not focusable without an onClick", () => {
    render(
      <AppStatusChip
        color={PRIORITY_CHIP_COLOR.CAUTION}
        label="Paramyxoviridae"
      />
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(
      screen.getByText("Paramyxoviridae").parentElement
    ).not.toHaveAttribute("tabindex");
  });
});
