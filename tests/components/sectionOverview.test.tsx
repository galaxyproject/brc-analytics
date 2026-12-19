import { createAppTheme } from "@databiosphere/findable-ui/lib/theme/theme";
import { ThemeProvider } from "@mui/material";
import { SectionOverview } from "@repo/shared/views/docs/components/SectionOverview/sectionOverview";
import type { Overview } from "@repo/shared/views/docs/components/SectionOverview/types";
import { render, screen } from "@testing-library/react";
import type { ReactElement } from "react";

/**
 * Renders the element under the app theme the card styles read from.
 * @param element - Element to render.
 */
function renderThemed(element: ReactElement): void {
  render(<ThemeProvider theme={createAppTheme()}>{element}</ThemeProvider>);
}

const DECK_ENTRY: Overview = {
  date: "2026/08/14",
  href: "/learn/presentations/some-deck/index.html",
  speaker: "Anton Nekrutenko",
  target: "_blank",
  title: "Genomic surveillance for the 2026 Cyclospora outbreak",
};

const IMAGE_ENTRY: Overview = {
  date: "2026/09/01",
  href: "/learn/blog/some-post",
  image: { src: "/learn/blog/some-post/hero.png" },
  title: "Off the catalogue: typing without a registry",
};

describe("SectionOverview", () => {
  test("renders nothing when overview is undefined", () => {
    const { container } = render(
      <ThemeProvider theme={createAppTheme()}>
        <SectionOverview overview={undefined} />
      </ThemeProvider>
    );

    expect(container.firstChild).toBeNull();
  });

  test("an entry without an image renders the title, speaker and date on the panel", () => {
    renderThemed(<SectionOverview overview={[DECK_ENTRY]} />);

    const heading = screen.getByRole("heading", {
      level: 4,
      name: DECK_ENTRY.title,
    });
    expect(heading).toBeTruthy();
    expect(screen.getByText(DECK_ENTRY.speaker as string)).toBeTruthy();
    expect(screen.getByText(DECK_ENTRY.date)).toBeTruthy();
  });

  test("an entry with target _blank links out in a new tab and warns screen readers", () => {
    renderThemed(<SectionOverview overview={[DECK_ENTRY]} />);

    const link = screen.getByRole("link");
    expect(link.getAttribute("href")).toBe(DECK_ENTRY.href);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.getByText("(opens in a new tab)")).toBeTruthy();
  });

  test("an entry with an image still renders the media and title with no new-tab warning", () => {
    renderThemed(<SectionOverview overview={[IMAGE_ENTRY]} />);

    const image = screen.getByRole("img", { name: IMAGE_ENTRY.title });
    expect(image.getAttribute("src")).toBe(IMAGE_ENTRY.image?.src as string);
    expect(screen.getByText(IMAGE_ENTRY.title)).toBeTruthy();
    expect(screen.getByRole("link").getAttribute("target")).toBe("_self");
    expect(screen.queryByText("(opens in a new tab)")).toBeNull();
  });
});
