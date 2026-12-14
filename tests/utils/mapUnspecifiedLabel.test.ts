import { mapUnspecifiedLabel } from "@repo/shared/utils/mapSelectCategoryValue";

describe("mapUnspecifiedLabel", () => {
  test("labels a missing value Unspecified", () => {
    expect(mapUnspecifiedLabel("")).toBe("Unspecified");
  });

  test("keeps a value", () => {
    expect(mapUnspecifiedLabel("Apicomplexa")).toBe("Apicomplexa");
  });
});
