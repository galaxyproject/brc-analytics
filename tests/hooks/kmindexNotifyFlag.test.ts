import { useKmindexSearch } from "@repo/shared/hooks/useKmindexSearch";
import { act, renderHook, waitFor } from "@testing-library/react";
import ky from "ky";

jest.mock("ky", () => ({
  __esModule: true,
  default: { get: jest.fn(), post: jest.fn() },
}));

const mockKy = ky as unknown as { get: jest.Mock; post: jest.Mock };

/**
 * A ky-like thenable whose .json() resolves to `value`.
 * @param value - Payload.
 * @returns An object exposing json().
 */
function jsonOf(value: unknown): { json: () => Promise<unknown> } {
  return { json: (): Promise<unknown> => Promise.resolve(value) };
}

describe("whether the search page offers an email", () => {
  afterEach(() => mockKy.get.mockReset());

  test.each([
    [true, true],
    [false, false],
    [undefined, false],
  ])(
    "reads notify_available %s from the index list as %s",
    async (flag, expected) => {
      mockKy.get.mockReturnValue(
        jsonOf({ count: 1, indexes: ["GENOMIC_BCT"], notify_available: flag })
      );

      const { result } = renderHook(() => useKmindexSearch());

      await waitFor(() => expect(result.current.isLoadingIndexes).toBe(false));
      expect(result.current.notifyAvailable).toBe(expected);
    }
  );

  test("a reset keeps the email field", async () => {
    mockKy.get.mockReturnValue(
      jsonOf({ count: 1, indexes: ["GENOMIC_BCT"], notify_available: true })
    );
    const { result } = renderHook(() => useKmindexSearch());
    await waitFor(() => expect(result.current.notifyAvailable).toBe(true));

    act(() => result.current.reset());

    expect(result.current.notifyAvailable).toBe(true);
  });
});
