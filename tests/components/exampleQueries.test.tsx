import { ExampleQueries } from "@brc/components/ExampleQueries/exampleQueries";
import { createAppTheme } from "@databiosphere/findable-ui/lib/theme/theme";
import { ThemeProvider } from "@mui/material";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
// jest-dom matchers aren't registered globally in this repo's jest config; opt
// in locally as the sibling suites do.
import "@testing-library/jest-dom";

const CATEGORY = "Assemblies";

const QUESTION = "What assemblies do you have for Plasmodium vivax?";

describe("ExampleQueries", () => {
  test("sends the question chosen from a menu, and closes the menu", async () => {
    const onSend = jest.fn();
    render(
      <ThemeProvider theme={createAppTheme()}>
        <ExampleQueries onSend={onSend} />
      </ThemeProvider>
    );

    fireEvent.click(screen.getByRole("button", { name: CATEGORY }));
    fireEvent.click(screen.getByRole("menuitem", { name: QUESTION }));

    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith(QUESTION);
    await waitFor(() =>
      expect(screen.queryByRole("menuitem")).not.toBeInTheDocument()
    );
  });
});
