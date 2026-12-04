import {
  appliedSort,
  useKmindexSearch,
} from "@repo/shared/hooks/useKmindexSearch";
import { act, renderHook, waitFor } from "@testing-library/react";
import ky, { HTTPError, TimeoutError } from "ky";

// The hook tells "still merging" from "this job is broken" with instanceof, so
// the stub has to carry error classes of its own rather than plain Errors.
jest.mock("ky", () => {
  class StubHTTPError extends Error {
    response: { json: () => Promise<unknown>; status: number };
    constructor(status: number, detail: unknown) {
      super(`HTTP ${status}`);
      this.response = {
        json: (): Promise<unknown> => Promise.resolve({ detail }),
        status,
      };
    }
  }
  class StubTimeoutError extends Error {}
  return {
    HTTPError: StubHTTPError,
    TimeoutError: StubTimeoutError,
    __esModule: true,
    default: { get: jest.fn(), post: jest.fn() },
  };
});

const mockKy = ky as unknown as {
  get: jest.Mock;
  post: jest.Mock;
};

// ky's real constructors take a Response; the stubs above take the two things
// a test actually cares about.
const MockHTTPError = HTTPError as unknown as new (
  status: number,
  detail: unknown
) => Error;
const MockTimeoutError = TimeoutError as unknown as new () => Error;

const JOB_ID = "dee9dc267ca2a401";

/**
 * Render the hook and let the on-mount index fetch settle inside act().
 * @returns The rendered hook result.
 */
async function renderSettled(): Promise<
  ReturnType<typeof renderHook<ReturnType<typeof useKmindexSearch>, unknown>>
> {
  const rendered = renderHook(() => useKmindexSearch());
  await act(async () => {
    await Promise.resolve();
  });
  return rendered;
}

/**
 * A ky-like thenable whose .json() resolves to `value`.
 * @param value - Payload the stubbed request should resolve to.
 * @returns An object exposing a json() promise, as ky does.
 */
function jsonOf(value: unknown): { json: () => Promise<unknown> } {
  return { json: (): Promise<unknown> => Promise.resolve(value) };
}

/**
 * A promise with its settle handles exposed, so a test can hold one request
 * open while a later one runs to completion.
 * @returns The pending promise alongside its resolve and reject.
 */
function deferred(): {
  promise: Promise<unknown>;
  reject: (reason: unknown) => void;
  resolve: (value: unknown) => void;
} {
  let resolve!: (value: unknown) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<unknown>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, reject, resolve };
}

/**
 * Advance fake time, letting each request settle before the next timer.
 * @param ms - Milliseconds to advance.
 */
async function advance(ms: number): Promise<void> {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });
}

const INDEXES = { count: 2, indexes: ["GENOMIC_BCT", "METAGENOMIC_ENV"] };

const RESULTS = {
  hits: [],
  job_id: JOB_ID,
  limit: 25,
  offset: 0,
  per_index: [{ hits_after_cap: 0, hits_before_cap: 0, index: "GENOMIC_BCT" }],
  query_name: "q",
  shards_failed: 0,
  shards_searched: 55,
  shards_with_hits: 33,
  sra_annotated: 0,
  sra_mirror_available: true,
  total_hits: 0,
  total_matches: 0,
  truncated: false,
};

const COMPLETE_STATUS = {
  is_complete: true,
  is_successful: true,
  job_id: JOB_ID,
  state: "ok",
};

function setUrl(search: string): void {
  window.history.replaceState(null, "", `/logan-search${search}`);
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  setUrl("");
  mockKy.get.mockImplementation((url: string) => {
    if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
    if (url.includes("/status")) return jsonOf(COMPLETE_STATUS);
    return jsonOf(RESULTS);
  });
  mockKy.post.mockReturnValue(jsonOf({ job_id: JOB_ID }));
});

afterEach(() => {
  jest.useRealTimers();
});

describe("job id in the URL", () => {
  it("reattaches to a job named in ?job= and loads its results", async () => {
    setUrl(`?job=${JOB_ID}`);

    const { result } = await renderSettled();

    expect(result.current.jobId).toBe(JOB_ID);

    // The reattach starts polling; one tick reaches the completed job.
    await act(async () => {
      jest.advanceTimersByTime(3000);
    });

    await waitFor(() => expect(result.current.results).not.toBeNull());
    expect(result.current.results?.job_id).toBe(JOB_ID);
  });

  it("a failed job's message keeps the end of stderr, where the reason is", async () => {
    setUrl(`?job=${JOB_ID}`);
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      return jsonOf({
        ...COMPLETE_STATUS,
        is_successful: false,
        state: "error",
        stderr: "x".repeat(600) + "Segmentation fault",
      });
    });

    const { result } = await renderSettled();
    await act(async () => {
      jest.advanceTimersByTime(3000);
    });

    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.error).toMatch(/^Job error: x+Segmentation fault$/);
  });

  it("does not reattach when no job is named", async () => {
    const { result } = await renderSettled();
    expect(result.current.jobId).toBeNull();
    expect(mockKy.get.mock.calls[0][1]).toMatchObject({
      credentials: "include",
    });
  });

  it("records the job id on submit so a reload can pick it up", async () => {
    const { result } = await renderSettled();

    await act(async () => {
      await result.current.submit({
        indexes: ["GENOMIC_BCT", "METAGENOMIC_ENV"],
        sequence: ">q\nACGT",
        threshold: 0.3,
        zvalue: 6,
      });
    });

    expect(new URLSearchParams(window.location.search).get("job")).toBe(JOB_ID);
  });

  it("clears the job id on reset", async () => {
    setUrl(`?job=${JOB_ID}`);
    const { result } = await renderSettled();

    act(() => {
      result.current.reset();
    });

    expect(new URLSearchParams(window.location.search).get("job")).toBeNull();
    expect(result.current.jobId).toBeNull();
  });
});

describe("session cookie", () => {
  it("sends the session cookie with submissions", async () => {
    mockKy.post.mockReturnValue(jsonOf({ job_id: JOB_ID }));
    const { result } = await renderSettled();
    await act(async () => {
      await result.current.submit({
        indexes: ["GENOMIC_BCT"],
        sequence: ">q\nACGT",
        threshold: 0.3,
        zvalue: 6,
      });
    });
    expect(mockKy.post.mock.calls[0][1]).toMatchObject({
      credentials: "include",
    });
  });
});

describe("which account the search ran under", () => {
  /**
   * Submit once against whatever mockKy.post is currently returning.
   * @returns The rendered hook result.
   */
  async function submitOnce(): Promise<
    ReturnType<typeof renderHook<ReturnType<typeof useKmindexSearch>, unknown>>
  > {
    const rendered = await renderSettled();
    await act(async () => {
      await rendered.result.current.submit({
        indexes: ["GENOMIC_BCT"],
        sequence: ">q\nACGT",
        threshold: 0.3,
        zvalue: 6,
      });
    });
    return rendered;
  }

  it("captures a service-account fallback from the submit response", async () => {
    mockKy.post.mockReturnValue(
      jsonOf({ identity: "service", job_id: JOB_ID })
    );
    const { result } = await submitOnce();
    expect(result.current.identity).toBe("service");
  });

  it("captures a user-account submission", async () => {
    mockKy.post.mockReturnValue(jsonOf({ identity: "user", job_id: JOB_ID }));
    const { result } = await submitOnce();
    expect(result.current.identity).toBe("user");
  });

  it("is null when the response says nothing about identity", async () => {
    mockKy.post.mockReturnValue(jsonOf({ job_id: JOB_ID }));
    const { result } = await submitOnce();
    expect(result.current.identity).toBeNull();
  });

  it("clears the identity on reset", async () => {
    mockKy.post.mockReturnValue(
      jsonOf({ identity: "service", job_id: JOB_ID })
    );
    const { result } = await submitOnce();

    act(() => {
      result.current.reset();
    });

    expect(result.current.identity).toBeNull();
  });
});

describe("the sort a response says it applied", () => {
  it("reads score order out of a response predating the field", () => {
    expect(appliedSort(RESULTS)).toEqual({ column: "score", order: "desc" });
  });

  it("reads back the pair a response carries", () => {
    expect(
      appliedSort({
        ...RESULTS,
        order: "asc" as const,
        sort: "country" as const,
      })
    ).toEqual({ column: "country", order: "asc" });
  });
});

describe("sort and page size", () => {
  /**
   * The searchParams of the most recent results request.
   * @returns The object ky was given, or undefined when nothing was fetched.
   */
  function lastResultsParams(): Record<string, unknown> | undefined {
    const calls = mockKy.get.mock.calls.filter(([url]) =>
      String(url).includes("/results")
    );
    return calls.at(-1)?.[1]?.searchParams;
  }

  /**
   * Reattach to a completed job, so the hook has a job id to page and sort.
   * @returns The rendered hook result, with its first page already loaded.
   */
  async function reattached(): Promise<
    ReturnType<typeof renderHook<ReturnType<typeof useKmindexSearch>, unknown>>
  > {
    setUrl(`?job=${JOB_ID}`);
    mockKy.get.mockImplementation(
      (url: string, options?: { searchParams?: Record<string, unknown> }) => {
        if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
        if (url.includes("/status")) return jsonOf(COMPLETE_STATUS);
        // The endpoint echoes the size it served and the sort it applied;
        // echoing the request back is the mirror-available path, where what
        // was asked for is what ran.
        const params = options?.searchParams ?? {};
        return jsonOf({
          ...RESULTS,
          limit: params.limit ?? RESULTS.limit,
          order: params.order ?? "desc",
          sort: params.sort ?? "score",
        });
      }
    );
    const rendered = await renderSettled();
    // The reattach starts polling; one tick reaches the completed job and
    // pulls the first page.
    await act(async () => {
      jest.advanceTimersByTime(3000);
    });
    await waitFor(() => expect(rendered.result.current.results).not.toBeNull());
    return rendered;
  }

  it("asks for the default page in score order", async () => {
    await reattached();
    expect(lastResultsParams()).toMatchObject({
      limit: 25,
      offset: 0,
      order: "desc",
      sort: "score",
    });
  });

  it("sorting by a text column starts ascending and goes back to page one", async () => {
    const { result } = await reattached();
    await act(async () => {
      await result.current.goToPage(50);
    });
    await act(async () => {
      await result.current.setSort("organism");
    });
    expect(lastResultsParams()).toMatchObject({
      offset: 0,
      order: "asc",
      sort: "organism",
    });
  });

  it("sorting the same column again flips the direction", async () => {
    const { result } = await reattached();
    await act(async () => {
      await result.current.setSort("organism");
    });
    await act(async () => {
      await result.current.setSort("organism");
    });
    expect(lastResultsParams()).toMatchObject({
      order: "desc",
      sort: "organism",
    });
  });

  it("asks again for ascending when the server fell back to score order", async () => {
    const { result } = await reattached();
    // The mirror cannot answer a metadata sort, so every page comes back in
    // score order however it was asked for, and score stays the lit header.
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      if (url.includes("/status")) return jsonOf(COMPLETE_STATUS);
      return jsonOf({
        ...RESULTS,
        order: "desc",
        sort: "score",
        sra_mirror_available: false,
      });
    });

    await act(async () => {
      await result.current.setSort("organism");
    });
    await act(async () => {
      await result.current.setSort("organism");
    });

    expect(lastResultsParams()).toMatchObject({
      order: "asc",
      sort: "organism",
    });
  });

  it("paging after a mirror fallback stays in the order on screen", async () => {
    const { result } = await reattached();
    // Score order comes back however the sort was asked for, and that is what
    // the reader is looking at, so page two has to ask for the same thing
    // rather than re-request the sort the mirror already refused.
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      if (url.includes("/status")) return jsonOf(COMPLETE_STATUS);
      return jsonOf({
        ...RESULTS,
        order: "desc",
        sort: "score",
        sra_mirror_available: false,
      });
    });

    await act(async () => {
      await result.current.setSort("organism");
    });
    await act(async () => {
      await result.current.goToPage(25);
    });

    expect(lastResultsParams()).toMatchObject({ order: "desc", sort: "score" });
  });

  it("the flip seeds from score order when the response carries no sort", async () => {
    // The default stub answers with RESULTS, which predates the sort fields:
    // the page on screen is in score order and says nothing about it, so a
    // click on the score header flips it rather than asking for desc again.
    setUrl(`?job=${JOB_ID}`);
    const { result } = await renderSettled();
    await act(async () => {
      jest.advanceTimersByTime(3000);
    });
    await waitFor(() => expect(result.current.results).not.toBeNull());

    await act(async () => {
      await result.current.setSort("score");
    });

    expect(lastResultsParams()).toMatchObject({ order: "asc", sort: "score" });
  });

  it("sorting by score starts descending", async () => {
    const { result } = await reattached();
    await act(async () => {
      await result.current.setSort("organism");
    });
    await act(async () => {
      await result.current.setSort("score");
    });
    expect(lastResultsParams()).toMatchObject({ order: "desc", sort: "score" });
  });

  it("changing the page size refetches from the first page at that size", async () => {
    const { result } = await reattached();
    await act(async () => {
      await result.current.goToPage(25);
    });
    await act(async () => {
      await result.current.setPageSize(100);
    });
    expect(lastResultsParams()).toMatchObject({ limit: 100, offset: 0 });
  });

  it("a failed page-size change leaves the next page at the size on screen", async () => {
    const { result } = await reattached();
    // The refetch at the new size never lands, so the rows on screen are
    // still the 25 the last successful response carried.
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => Promise.reject(new Error("boom")),
    }));
    await act(async () => {
      await result.current.setPageSize(100);
    });
    await act(async () => {
      await result.current.goToPage(25);
    });

    expect(lastResultsParams()).toMatchObject({ limit: 25, offset: 25 });
    expect(result.current.pageSize).toBe(25);
  });

  it("a failed sort change leaves the next page in the order on screen", async () => {
    const { result } = await reattached();
    // Same for the order: the header still lights the score column the last
    // successful response echoed.
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => Promise.reject(new Error("boom")),
    }));
    await act(async () => {
      await result.current.setSort("organism");
    });
    await act(async () => {
      await result.current.goToPage(25);
    });

    expect(lastResultsParams()).toMatchObject({ order: "desc", sort: "score" });
    expect(result.current.sort).toEqual({ column: "score", order: "desc" });
  });

  it("a stale page-size failure does not undo a later change", async () => {
    const { result } = await reattached();
    // Nothing disables the size selector while a request is in flight and a
    // cold fetch runs for minutes, so two changes can be outstanding at once.
    // Hold the first one open.
    const pending = deferred();
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => pending.promise,
    }));
    let stale!: Promise<void>;
    await act(async () => {
      stale = result.current.setPageSize(100);
      await Promise.resolve();
    });

    // The second change answers while the first is still waiting.
    mockKy.get.mockImplementationOnce(() => jsonOf({ ...RESULTS, limit: 50 }));
    await act(async () => {
      await result.current.setPageSize(50);
    });

    await act(async () => {
      pending.reject(new Error("boom"));
      await stale;
    });
    await act(async () => {
      await result.current.goToPage(50);
    });

    expect(result.current.pageSize).toBe(50);
    expect(lastResultsParams()).toMatchObject({ limit: 50, offset: 50 });
  });

  it("a stale sort failure does not undo a later change", async () => {
    const { result } = await reattached();
    // Same race on the headers: the country sort answers while the organism
    // one is still out.
    const pending = deferred();
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => pending.promise,
    }));
    let stale!: Promise<void>;
    await act(async () => {
      stale = result.current.setSort("organism");
      await Promise.resolve();
    });

    // The stub echoes the request, so this one comes back sorted by country
    // ascending, which is what the header then lights.
    await act(async () => {
      await result.current.setSort("country");
    });

    await act(async () => {
      pending.reject(new Error("boom"));
      await stale;
    });
    await act(async () => {
      await result.current.goToPage(50);
    });

    expect(result.current.sort).toEqual({ column: "country", order: "asc" });
    expect(lastResultsParams()).toMatchObject({
      order: "asc",
      sort: "country",
    });
  });

  it("a failed size change does not undo a sort that landed at the new size", async () => {
    const { result } = await reattached();
    // Every request carries the size and the sort together, so the sort that
    // answers second lands at the size the first one asked for. Hold the size
    // change open while that happens.
    const pending = deferred();
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => pending.promise,
    }));
    let stale!: Promise<void>;
    await act(async () => {
      stale = result.current.setPageSize(100);
      await Promise.resolve();
    });

    mockKy.get.mockImplementationOnce(() =>
      jsonOf({
        ...RESULTS,
        limit: 100,
        offset: 0,
        order: "asc",
        sort: "organism",
      })
    );
    await act(async () => {
      await result.current.setSort("organism");
    });
    expect(lastResultsParams()).toMatchObject({ limit: 100, sort: "organism" });

    await act(async () => {
      pending.reject(new Error("boom"));
      await stale;
    });
    await act(async () => {
      await result.current.goToPage(100);
    });

    expect(result.current.pageSize).toBe(100);
    expect(result.current.sort).toEqual({ column: "organism", order: "asc" });
    expect(lastResultsParams()).toMatchObject({
      limit: 100,
      offset: 100,
      order: "asc",
      sort: "organism",
    });
  });

  it("a stale success does not overwrite a newer page", async () => {
    const { result } = await reattached();
    // Two size changes out at once again, but this time the slow one comes
    // back too: landing it would put a page the reader has already moved off
    // back on screen.
    const pending = deferred();
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => pending.promise,
    }));
    let stale!: Promise<void>;
    await act(async () => {
      stale = result.current.setPageSize(100);
      await Promise.resolve();
    });

    mockKy.get.mockImplementationOnce(() => jsonOf({ ...RESULTS, limit: 50 }));
    await act(async () => {
      await result.current.setPageSize(50);
    });

    await act(async () => {
      pending.resolve({ ...RESULTS, limit: 100 });
      await stale;
    });

    expect(result.current.results?.limit).toBe(50);
    expect(result.current.pageSize).toBe(50);

    await act(async () => {
      await result.current.goToPage(50);
    });
    expect(lastResultsParams()).toMatchObject({ limit: 50, offset: 50 });
  });

  it("a page fetch that fails while a size change is out wins, and the size change is dropped", async () => {
    const { result } = await reattached();
    // Paging moves no ref of its own, so its failure has nothing to roll back
    // -- but it is the newest thing the reader asked for, and they are owed
    // the banner and the page they are still on, not the pending size.
    const pending = deferred();
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => pending.promise,
    }));
    let stale!: Promise<void>;
    await act(async () => {
      stale = result.current.setPageSize(100);
      await Promise.resolve();
    });

    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => Promise.reject(new Error("boom")),
    }));
    await act(async () => {
      await result.current.goToPage(25);
    });

    await act(async () => {
      pending.resolve({ ...RESULTS, limit: 100 });
      await stale;
    });

    expect(result.current.results?.limit).toBe(25);
    expect(result.current.pageSize).toBe(25);
    expect(result.current.error).toBe("boom");

    await act(async () => {
      await result.current.goToPage(25);
    });
    expect(lastResultsParams()).toMatchObject({ limit: 25, offset: 25 });
  });

  it("paging keeps the current sort and size", async () => {
    const { result } = await reattached();
    await act(async () => {
      await result.current.setPageSize(50);
    });
    await act(async () => {
      await result.current.setSort("country");
    });
    await act(async () => {
      await result.current.goToPage(100);
    });
    expect(lastResultsParams()).toMatchObject({
      limit: 50,
      offset: 100,
      order: "asc",
      sort: "country",
    });
  });

  it("a new search goes back to score order but keeps the page size", async () => {
    const { result } = await reattached();
    await act(async () => {
      await result.current.setPageSize(100);
    });
    await act(async () => {
      await result.current.setSort("organism");
    });

    await act(async () => {
      await result.current.submit({
        indexes: ["GENOMIC_BCT"],
        sequence: ">q\nACGT",
        threshold: 0.3,
        zvalue: 6,
      });
    });
    await act(async () => {
      jest.advanceTimersByTime(3000);
    });

    await waitFor(() =>
      expect(lastResultsParams()).toMatchObject({
        limit: 100,
        offset: 0,
        order: "desc",
        sort: "score",
      })
    );
    expect(result.current.sort).toEqual({ column: "score", order: "desc" });
    expect(result.current.pageSize).toBe(100);
  });

  it("a request still out when the search is reset does not land", async () => {
    const { result } = await reattached();
    // Clearing the search while a page fetch is out must not put the old job's
    // rows back on what is now an empty screen.
    const pending = deferred();
    mockKy.get.mockImplementationOnce(() => ({
      json: (): Promise<unknown> => pending.promise,
    }));
    let stale!: Promise<void>;
    await act(async () => {
      stale = result.current.goToPage(25);
      await Promise.resolve();
    });

    act(() => {
      result.current.reset();
    });

    await act(async () => {
      pending.resolve({ ...RESULTS, offset: 25 });
      await stale;
    });

    expect(result.current.results).toBeNull();
  });
});

describe("a merge that outlives the request", () => {
  // What the backend answers while another request is still merging the job's
  // shards. ky does not throw on a 202, so the hook sees a Response.
  const STILL_MERGING = {
    json: (): Promise<unknown> =>
      Promise.resolve({ detail: `Results for job ${JOB_ID} are being merged` }),
    status: 202,
  };

  /**
   * Results requests made so far.
   * @returns How many times the results endpoint was asked.
   */
  function resultsCalls(): number {
    return mockKy.get.mock.calls.filter(([url]) =>
      String(url).includes("/results")
    ).length;
  }

  /**
   * Reattach to a completed job, answering each results request in turn.
   * @param answers - One per results request; the last one repeats.
   * @returns The rendered hook result, with the first request already out.
   */
  async function reattachedWith(
    answers: (() => unknown)[]
  ): Promise<
    ReturnType<typeof renderHook<ReturnType<typeof useKmindexSearch>, unknown>>
  > {
    setUrl(`?job=${JOB_ID}`);
    let asked = 0;
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      if (url.includes("/status")) return jsonOf(COMPLETE_STATUS);
      const answer = answers[Math.min(asked, answers.length - 1)];
      asked += 1;
      return answer();
    });
    const rendered = await renderSettled();
    // The reattach starts polling; one tick reaches the completed job and
    // makes the first results request.
    await act(async () => {
      jest.advanceTimersByTime(3000);
    });
    return rendered;
  }

  it("asks again after a 202 and lands the results", async () => {
    const { result } = await reattachedWith([
      (): unknown => STILL_MERGING,
      (): unknown => jsonOf(RESULTS),
    ]);

    // Still merging is neither a failure nor an empty result: the spinner
    // stays up and the table stays away.
    expect(result.current.results).toBeNull();
    expect(result.current.error).toBeNull();
    expect(result.current.isLoadingResults).toBe(true);

    // Halfway through the wait, nothing has changed.
    await act(async () => {
      jest.advanceTimersByTime(7000);
    });
    expect(resultsCalls()).toBe(1);
    expect(result.current.isLoadingResults).toBe(true);

    await act(async () => {
      jest.advanceTimersByTime(8000);
    });

    await waitFor(() => expect(result.current.results).not.toBeNull());
    expect(resultsCalls()).toBe(2);
    expect(result.current.error).toBeNull();
    expect(result.current.isLoadingResults).toBe(false);
  });

  it("asks again after the request times out", async () => {
    // The merge ran past the request's own 300 s, which is what a search over
    // many indexes does routinely.
    const { result } = await reattachedWith([
      (): unknown => {
        throw new MockTimeoutError();
      },
      (): unknown => jsonOf(RESULTS),
    ]);

    expect(result.current.error).toBeNull();
    expect(result.current.isLoadingResults).toBe(true);

    await act(async () => {
      jest.advanceTimersByTime(15000);
    });

    await waitFor(() => expect(result.current.results).not.toBeNull());
    expect(resultsCalls()).toBe(2);
    expect(result.current.error).toBeNull();
    expect(result.current.isLoadingResults).toBe(false);
  });

  it("asks again after the proxy gives up with a 504", async () => {
    // nginx stopped waiting on the backend; the backend did not stop merging.
    const { result } = await reattachedWith([
      (): unknown => {
        throw new MockHTTPError(504, "Gateway Time-out");
      },
      (): unknown => jsonOf(RESULTS),
    ]);

    expect(result.current.error).toBeNull();
    expect(result.current.isLoadingResults).toBe(true);

    await act(async () => {
      jest.advanceTimersByTime(15000);
    });

    await waitFor(() => expect(result.current.results).not.toBeNull());
    expect(resultsCalls()).toBe(2);
    expect(result.current.error).toBeNull();
    expect(result.current.isLoadingResults).toBe(false);
  });

  it("gives up once the job has been merging for an hour", async () => {
    const { result } = await reattachedWith([(): unknown => STILL_MERGING]);
    // The first 202 stamped the clock; the next arrives past the budget,
    // which is as long as the backend keeps a partial result anyway.
    const nowSpy = jest
      .spyOn(Date, "now")
      .mockReturnValue(Date.now() + 60 * 60 * 1000 + 1);

    await act(async () => {
      jest.advanceTimersByTime(15000);
    });
    nowSpy.mockRestore();

    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.error).toBe(
      "Results are still being merged after an hour. Reload later to try again."
    );
    expect(result.current.isLoadingResults).toBe(false);

    // And it stops asking.
    const asked = resultsCalls();
    await act(async () => {
      jest.advanceTimersByTime(60000);
    });
    expect(resultsCalls()).toBe(asked);
  });

  it("a pending re-ask does not fire for a search the page has left", async () => {
    const { result } = await reattachedWith([
      (): unknown => STILL_MERGING,
      (): unknown => jsonOf(RESULTS),
    ]);
    const asked = resultsCalls();

    act(() => {
      result.current.reset();
    });

    await act(async () => {
      jest.advanceTimersByTime(60000);
    });

    expect(resultsCalls()).toBe(asked);
    expect(result.current.results).toBeNull();
    expect(result.current.isLoadingResults).toBe(false);
  });

  it("a newer request takes over the re-ask a 202 booked", async () => {
    // A page-size change during the wait is a request for the same job, and it
    // is answered. The booking it superseded must not ask a third time.
    const { result } = await reattachedWith([
      (): unknown => STILL_MERGING,
      (): unknown => jsonOf({ ...RESULTS, limit: 50 }),
    ]);
    expect(resultsCalls()).toBe(1);

    await act(async () => {
      await result.current.setPageSize(50);
    });

    await waitFor(() => expect(result.current.results).not.toBeNull());
    expect(result.current.results?.limit).toBe(50);
    expect(resultsCalls()).toBe(2);

    // The 202's timer would have come due somewhere in here.
    await act(async () => {
      jest.advanceTimersByTime(30000);
    });
    expect(resultsCalls()).toBe(2);
    expect(result.current.error).toBeNull();
  });

  it("two waits in a row leave nothing behind for a reset to miss", async () => {
    // Everything is answered 202, so the sort request goes out while the first
    // wait is still booked -- reset has one booking to clear, not two.
    const { result } = await reattachedWith([(): unknown => STILL_MERGING]);

    await act(async () => {
      await result.current.setSort("score");
    });
    expect(resultsCalls()).toBe(2);

    act(() => {
      result.current.reset();
    });

    await act(async () => {
      jest.advanceTimersByTime(30000);
    });

    expect(resultsCalls()).toBe(2);
    expect(result.current.results).toBeNull();
    expect(result.current.error).toBeNull();
  });

  it("a server error still raises the banner straight away", async () => {
    const { result } = await reattachedWith([
      (): unknown => {
        throw new MockHTTPError(500, "Failed to get kmindex results: boom");
      },
    ]);

    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.error).toBe("Failed to get kmindex results: boom");
    expect(result.current.isLoadingResults).toBe(false);
    expect(resultsCalls()).toBe(1);
  });
});

describe("submit errors", () => {
  const SUBMISSION = {
    indexes: ["GENOMIC_BCT"],
    sequence: ">q\nACGT",
    threshold: 0.5,
    zvalue: 6,
  };

  it("resolves to the new job id", async () => {
    const { result } = await renderSettled();

    let jobId: string | null = null;
    await act(async () => {
      jobId = await result.current.submit(SUBMISSION);
    });

    expect(jobId).toBe(JOB_ID);
  });

  it("shows the status, not an upstream HTML error page, as the message", async () => {
    mockKy.post.mockReturnValue({
      json: (): Promise<unknown> =>
        Promise.reject(
          new MockHTTPError(
            502,
            "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head><body>nginx</body></html>"
          )
        ),
    });
    const { result } = await renderSettled();

    let jobId: string | null = "unset";
    await act(async () => {
      jobId = await result.current.submit(SUBMISSION);
    });

    expect(jobId).toBeNull();
    expect(result.current.error).toBe("HTTP 502");
  });

  it("keeps a plain-text detail", async () => {
    mockKy.post.mockReturnValue({
      json: (): Promise<unknown> =>
        Promise.reject(
          new MockHTTPError(400, "Query sequence cannot be empty")
        ),
    });
    const { result } = await renderSettled();

    await act(async () => {
      await result.current.submit(SUBMISSION);
    });

    expect(result.current.error).toBe("Query sequence cannot be empty");
  });

  it("reads the messages out of a FastAPI validation list", async () => {
    mockKy.post.mockReturnValue({
      json: (): Promise<unknown> =>
        Promise.reject(
          new MockHTTPError(422, [
            {
              input: ">a\nACGT\n>b\nACGT",
              loc: ["body", "sequence"],
              msg: "Value error, Submit one sequence per query; multi-record FASTA is not supported",
              type: "value_error",
            },
          ])
        ),
    });
    const { result } = await renderSettled();

    await act(async () => {
      await result.current.submit(SUBMISSION);
    });

    expect(result.current.error).toBe(
      "Value error, Submit one sequence per query; multi-record FASTA is not supported"
    );
  });

  it("falls back to the status for a detail that is neither text nor messages", async () => {
    mockKy.post.mockReturnValue({
      json: (): Promise<unknown> =>
        Promise.reject(new MockHTTPError(422, [{ loc: ["body"] }])),
    });
    const { result } = await renderSettled();

    await act(async () => {
      await result.current.submit(SUBMISSION);
    });

    expect(result.current.error).toBe("HTTP 422");
  });
});

describe("polling a job while Galaxy is unreachable", () => {
  const RUNNING_STATUS = {
    is_complete: false,
    is_successful: false,
    job_id: JOB_ID,
    state: "running",
  };

  /**
   * Status requests made so far.
   * @returns How many times the status endpoint was asked.
   */
  function statusCalls(): number {
    return mockKy.get.mock.calls.filter(([url]) =>
      String(url).includes("/status")
    ).length;
  }

  /**
   * Reattach to a job, answering each status request in turn.
   * @param answers - One per status request; the last one repeats.
   * @returns The rendered hook result, before the first tick.
   */
  async function pollingWith(
    answers: (() => unknown)[]
  ): Promise<
    ReturnType<typeof renderHook<ReturnType<typeof useKmindexSearch>, unknown>>
  > {
    setUrl(`?job=${JOB_ID}`);
    let asked = 0;
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      if (url.includes("/status")) {
        const answer = answers[Math.min(asked, answers.length - 1)];
        asked += 1;
        return answer();
      }
      return jsonOf(RESULTS);
    });
    return renderSettled();
  }

  const galaxyDown = (): unknown => ({
    json: (): Promise<unknown> =>
      Promise.reject(new MockHTTPError(500, "Failed to get job status: down")),
  });
  const running = (): unknown => jsonOf(RUNNING_STATUS);

  it("backs off on consecutive failures, capped at a minute", async () => {
    await pollingWith([galaxyDown]);

    // 3 s to the first ask, then 6, 12, 24, 48, and a minute from there on.
    await advance(3000);
    expect(statusCalls()).toBe(1);
    await advance(5999);
    expect(statusCalls()).toBe(1);
    await advance(1);
    expect(statusCalls()).toBe(2);
    await advance(12000 + 24000 + 48000);
    expect(statusCalls()).toBe(5);
    await advance(60000);
    expect(statusCalls()).toBe(6);
    await advance(60000);
    expect(statusCalls()).toBe(7);
  });

  it("leaves the retrying to the backoff rather than ky", async () => {
    await pollingWith([galaxyDown]);

    await advance(3000);
    const [, options] = mockKy.get.mock.calls.find(([url]) =>
      String(url).includes("/status")
    );
    expect(options).toMatchObject({ retry: 0 });
  });

  it("goes back to the normal interval once a request succeeds", async () => {
    await pollingWith([galaxyDown, galaxyDown, running]);

    await advance(3000 + 6000 + 12000);
    expect(statusCalls()).toBe(3);

    await advance(3000);
    expect(statusCalls()).toBe(4);
  });

  it("says nothing about a short blip", async () => {
    const { result } = await pollingWith([running, galaxyDown, running]);

    await advance(3000);
    expect(result.current.jobStatus?.state).toBe("running");

    await advance(3000);
    expect(statusCalls()).toBe(2);
    expect(result.current.pollWarning).toBeNull();
    expect(result.current.error).toBeNull();
    expect(result.current.jobStatus?.state).toBe("running");
  });

  it("says so once the failures persist, and clears it on recovery", async () => {
    const { result } = await pollingWith([
      running,
      galaxyDown,
      galaxyDown,
      galaxyDown,
      running,
    ]);

    await advance(3000 + 3000 + 6000);
    expect(statusCalls()).toBe(3);
    expect(result.current.pollWarning).toBeNull();

    await advance(12000);
    expect(statusCalls()).toBe(4);
    expect(result.current.pollWarning).toBe(
      "Failed to get job status: down -- still trying."
    );
    // A warning, not a stop: the job's last known state stays up, and
    // nothing reads the search as over.
    expect(result.current.error).toBeNull();
    expect(result.current.jobStatus?.state).toBe("running");

    await advance(24000);
    expect(statusCalls()).toBe(5);
    expect(result.current.pollWarning).toBeNull();
    expect(result.current.jobStatus?.state).toBe("running");
  });

  it("doesn't double the stop when the backend's message has one", async () => {
    const statusDown = (): unknown => ({
      json: (): Promise<unknown> =>
        Promise.reject(
          new MockHTTPError(
            503,
            "Galaxy isn't answering right now, so the search's status can't be read."
          )
        ),
    });
    const { result } = await pollingWith([statusDown]);

    await advance(3000 + 6000 + 12000);
    expect(result.current.pollWarning).toBe(
      "Galaxy isn't answering right now, so the search's status can't be read -- still trying."
    );
  });

  it("stops asking about a job Galaxy says does not exist", async () => {
    const { result } = await pollingWith([
      (): unknown => ({
        json: (): Promise<unknown> =>
          Promise.reject(new MockHTTPError(404, "Job not found")),
      }),
    ]);

    await advance(3000);
    expect(result.current.error).toBe("Job not found");
    expect(result.current.pollWarning).toBeNull();

    await advance(10 * 60000);
    expect(statusCalls()).toBe(1);
  });

  it("does not stack a second request behind a slow one", async () => {
    const pending = deferred();
    await pollingWith([(): unknown => ({ json: () => pending.promise })]);

    await advance(3000);
    await advance(30000);
    expect(statusCalls()).toBe(1);
  });

  it("a warning does not outlive the search it was about", async () => {
    const { result } = await pollingWith([galaxyDown]);

    await advance(3000 + 6000 + 12000);
    expect(result.current.pollWarning).not.toBeNull();

    act(() => {
      result.current.reset();
    });
    expect(result.current.pollWarning).toBeNull();
  });

  it("a request out when the search is reset does not start polling again", async () => {
    const pending = deferred();
    const { result } = await pollingWith([
      (): unknown => ({ json: () => pending.promise }),
      running,
    ]);

    await advance(3000);
    act(() => {
      result.current.reset();
    });
    await act(async () => {
      pending.resolve(RUNNING_STATUS);
      await Promise.resolve();
    });

    await advance(60000);
    expect(statusCalls()).toBe(1);
    expect(result.current.jobStatus).toBeNull();
  });
});

describe("a search Galaxy is still holding", () => {
  const REQUEST_ID = "aaaaaaaaaaaaaaaa";
  const SUBMISSION = {
    indexes: ["GENOMIC_BCT"],
    sequence: ">q\nACGT",
    threshold: 0.5,
    zvalue: 6,
  };
  const QUEUED = {
    identity: "service",
    message: "queued",
    status: "queued",
    tool_request_id: REQUEST_ID,
  };

  /**
   * Answer each poll of the queued request in turn; the last answer repeats.
   * @param answers - One per request poll.
   */
  function requestAnswers(answers: (() => unknown)[]): void {
    let asked = 0;
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      if (url.includes("/kmindex/requests/")) {
        const answer = answers[Math.min(asked, answers.length - 1)];
        asked += 1;
        return answer();
      }
      if (url.includes("/status")) return jsonOf(COMPLETE_STATUS);
      return jsonOf(RESULTS);
    });
  }

  const stillQueued = (): unknown =>
    jsonOf({ job_id: null, status: "queued", tool_request_id: REQUEST_ID });
  const jobMade = (): unknown =>
    jsonOf({
      job_id: JOB_ID,
      status: "submitted",
      tool_request_id: REQUEST_ID,
    });

  /**
   * Request polls made so far.
   * @returns How many times the queued request was asked about.
   */
  function requestCalls(): number {
    return mockKy.get.mock.calls.filter(([url]) =>
      String(url).includes("/kmindex/requests/")
    ).length;
  }

  beforeEach(() => {
    mockKy.post.mockReturnValue(jsonOf(QUEUED));
  });

  it("waits on the request instead of reporting a failure", async () => {
    requestAnswers([stillQueued]);
    const { result } = await renderSettled();

    let settled = false;
    act(() => {
      result.current.submit(SUBMISSION).then(() => {
        settled = true;
      });
    });
    await advance(0);

    expect(result.current.error).toBeNull();
    expect(result.current.isSubmitting).toBe(false);
    expect(result.current.pendingRequestId).toBe(REQUEST_ID);
    expect(result.current.jobId).toBeNull();
    expect(new URLSearchParams(window.location.search).get("request")).toBe(
      REQUEST_ID
    );
    // The caller is still waiting for the job, not told the search failed.
    expect(settled).toBe(false);
  });

  it("follows the job once Galaxy makes it, and submit resolves to it", async () => {
    requestAnswers([stillQueued, stillQueued, jobMade]);
    const { result } = await renderSettled();

    let submitted: Promise<string | null> = Promise.resolve(null);
    act(() => {
      submitted = result.current.submit(SUBMISSION);
    });
    await advance(60000);

    await expect(submitted).resolves.toBe(JOB_ID);
    expect(result.current.pendingRequestId).toBeNull();
    expect(result.current.jobId).toBe(JOB_ID);
    const params = new URLSearchParams(window.location.search);
    expect(params.get("job")).toBe(JOB_ID);
    expect(params.get("request")).toBeNull();
    expect(result.current.results).not.toBeNull();
  });

  it("picks the wait back up from ?request= after a reload", async () => {
    setUrl(`?request=${REQUEST_ID}`);
    requestAnswers([stillQueued, jobMade]);

    const { result } = await renderSettled();
    expect(result.current.pendingRequestId).toBe(REQUEST_ID);

    await advance(60000);
    expect(result.current.jobId).toBe(JOB_ID);
  });

  it("keeps asking through a Galaxy outage, backing off", async () => {
    const down = (): unknown => ({
      json: (): Promise<unknown> =>
        Promise.reject(new MockHTTPError(502, "Could not reach Galaxy")),
    });
    requestAnswers([down]);
    const { result } = await renderSettled();
    let settled = false;
    act(() => {
      result.current.submit(SUBMISSION).then(() => {
        settled = true;
      });
    });

    await advance(10 * 60000);
    // Every few seconds for ten minutes would be well over a hundred.
    expect(requestCalls()).toBeLessThan(20);
    expect(requestCalls()).toBeGreaterThan(5);
    expect(result.current.error).toBeNull();
    expect(result.current.pollWarning).toMatch(/still trying/);
    expect(result.current.pendingRequestId).toBe(REQUEST_ID);
    expect(settled).toBe(false);
  });

  it.each([
    [404, "Galaxy has no such queued search"],
    [422, "Galaxy could not start this search. Submit it again."],
  ])("stops with the reason on a %i", async (status, detail) => {
    requestAnswers([
      (): unknown => ({
        json: (): Promise<unknown> =>
          Promise.reject(new MockHTTPError(status, detail)),
      }),
    ]);
    const { result } = await renderSettled();

    let submitted: Promise<string | null> = Promise.resolve("unset");
    act(() => {
      submitted = result.current.submit(SUBMISSION);
    });
    await advance(60000);

    await expect(submitted).resolves.toBeNull();
    expect(result.current.error).toBe(detail);
    expect(result.current.pendingRequestId).toBeNull();
    const calls = requestCalls();
    await advance(5 * 60000);
    expect(requestCalls()).toBe(calls);
  });

  it("a reset ends the wait, and submit resolves to nothing", async () => {
    requestAnswers([stillQueued]);
    const { result } = await renderSettled();
    let submitted: Promise<string | null> = Promise.resolve("unset");
    act(() => {
      submitted = result.current.submit(SUBMISSION);
    });
    await advance(0);

    act(() => {
      result.current.reset();
    });

    await expect(submitted).resolves.toBeNull();
    expect(result.current.pendingRequestId).toBeNull();
    expect(
      new URLSearchParams(window.location.search).get("request")
    ).toBeNull();
    const calls = requestCalls();
    await advance(5 * 60000);
    expect(requestCalls()).toBe(calls);
  });

  it("a new search ends the wait on the old one", async () => {
    requestAnswers([stillQueued]);
    const { result } = await renderSettled();
    let first: Promise<string | null> = Promise.resolve("unset");
    act(() => {
      first = result.current.submit(SUBMISSION);
    });
    await advance(0);

    mockKy.post.mockReturnValue(jsonOf({ job_id: JOB_ID }));
    await act(async () => {
      await result.current.submit(SUBMISSION);
    });

    await expect(first).resolves.toBeNull();
    expect(result.current.pendingRequestId).toBeNull();
    expect(result.current.jobId).toBe(JOB_ID);
    expect(
      new URLSearchParams(window.location.search).get("request")
    ).toBeNull();
  });

  it("a held search sent after a finished one survives a reload", async () => {
    setUrl(`?job=${JOB_ID}`);
    requestAnswers([stillQueued]);
    const first = await renderSettled();
    let submitted: Promise<string | null> = Promise.resolve(null);
    act(() => {
      submitted = first.result.current.submit(SUBMISSION);
    });
    await advance(0);

    const params = new URLSearchParams(window.location.search);
    expect(params.get("request")).toBe(REQUEST_ID);
    expect(params.get("job")).toBeNull();

    first.unmount();
    await expect(submitted).resolves.toBeNull();
    const { result } = await renderSettled();
    expect(result.current.pendingRequestId).toBe(REQUEST_ID);
    expect(result.current.jobId).toBeNull();
  });

  it("a 202 that lands after a reset does not start the wait", async () => {
    requestAnswers([stillQueued]);
    const answer = deferred();
    mockKy.post.mockReturnValue({ json: () => answer.promise });
    const { result } = await renderSettled();
    let submitted: Promise<string | null> = Promise.resolve("unset");
    act(() => {
      submitted = result.current.submit(SUBMISSION);
    });

    act(() => {
      result.current.reset();
    });
    await act(async () => {
      answer.resolve(QUEUED);
      await Promise.resolve();
    });

    await expect(submitted).resolves.toBeNull();
    expect(result.current.pendingRequestId).toBeNull();
    expect(
      new URLSearchParams(window.location.search).get("request")
    ).toBeNull();
    await advance(5 * 60000);
    expect(requestCalls()).toBe(0);
  });

  it("a submit that fails after a reset says nothing", async () => {
    const answer = deferred();
    mockKy.post.mockReturnValue({ json: () => answer.promise });
    const { result } = await renderSettled();
    act(() => {
      result.current.submit(SUBMISSION).catch(() => undefined);
    });

    act(() => {
      result.current.reset();
    });
    await act(async () => {
      answer.reject(new MockHTTPError(500, "Failed to submit kmindex query"));
      await Promise.resolve();
    });
    await advance(0);

    expect(result.current.error).toBeNull();
  });

  /**
   * An error whose body is still being read when it's thrown.
   * @param status - HTTP status.
   * @returns The error, and a function that hands over its detail.
   */
  function errorReadSlowly(status: number): {
    error: Error;
    finishReading: (detail: string) => void;
  } {
    const body = deferred();
    const error = new MockHTTPError(status, "");
    (
      error as unknown as { response: { json: () => Promise<unknown> } }
    ).response.json = (): Promise<unknown> => body.promise;
    return {
      error,
      finishReading: (detail): void => body.resolve({ detail }),
    };
  }

  it.each<[string, () => { answer: () => unknown; settle: () => void }]>([
    [
      "the job Galaxy made",
      (): { answer: () => unknown; settle: () => void } => {
        const out = deferred();
        return {
          answer: (): unknown => ({ json: () => out.promise }),
          settle: (): void =>
            out.resolve({
              job_id: JOB_ID,
              status: "submitted",
              tool_request_id: REQUEST_ID,
            }),
        };
      },
    ],
    [
      "an outage",
      (): { answer: () => unknown; settle: () => void } => {
        const out = deferred();
        return {
          answer: (): unknown => ({ json: () => out.promise }),
          settle: (): void => out.reject(new MockHTTPError(502, "down")),
        };
      },
    ],
    [
      "a dropped request's reason",
      (): { answer: () => unknown; settle: () => void } => {
        const { error, finishReading } = errorReadSlowly(404);
        return {
          answer: (): unknown => ({ json: () => Promise.reject(error) }),
          settle: (): void => finishReading("Galaxy has no such queued search"),
        };
      },
    ],
    [
      "a lapsed session's warning",
      (): { answer: () => unknown; settle: () => void } => {
        const { error, finishReading } = errorReadSlowly(403);
        return {
          answer: (): unknown => ({ json: () => Promise.reject(error) }),
          settle: (): void => finishReading("Sign in again"),
        };
      },
    ],
  ])("%s, arriving after a reset, does not land", async (_name, make) => {
    const { answer, settle } = make();
    requestAnswers([answer]);
    const { result } = await renderSettled();
    act(() => {
      result.current.submit(SUBMISSION).catch(() => undefined);
    });
    await advance(10000);
    expect(requestCalls()).toBe(1);

    act(() => {
      result.current.reset();
    });
    await act(async () => {
      settle();
      await Promise.resolve();
    });
    await advance(5 * 60000);

    expect(result.current.error).toBeNull();
    expect(result.current.pollWarning).toBeNull();
    expect(result.current.jobId).toBeNull();
    expect(result.current.pendingRequestId).toBeNull();
    const params = new URLSearchParams(window.location.search);
    expect(params.get("job")).toBeNull();
    expect(params.get("request")).toBeNull();
    expect(requestCalls()).toBe(1);
  });

  it("gives up on a request Galaxy is still holding after a day", async () => {
    requestAnswers([stillQueued]);
    const { result } = await renderSettled();
    let submitted: Promise<string | null> = Promise.resolve("unset");
    act(() => {
      submitted = result.current.submit(SUBMISSION);
    });
    await advance(0);

    jest.setSystemTime(Date.now() + 23 * 60 * 60 * 1000);
    await advance(10000);
    expect(result.current.pendingRequestId).toBe(REQUEST_ID);
    expect(result.current.error).toBeNull();

    jest.setSystemTime(Date.now() + 60 * 60 * 1000);
    await advance(10000);

    await expect(submitted).resolves.toBeNull();
    expect(result.current.error).toBe(
      "Galaxy still hasn't started this search after a day. Send it again."
    );
    expect(result.current.pendingRequestId).toBeNull();
    expect(
      new URLSearchParams(window.location.search).get("request")
    ).toBeNull();
    const calls = requestCalls();
    await advance(5 * 60000);
    expect(requestCalls()).toBe(calls);
  });
});

describe("waiting on a held search through a lapsed session", () => {
  const REQUEST_ID = "aaaaaaaaaaaaaaaa";
  const SIGN_IN =
    "Sign in as the account that sent this search to keep following it.";

  it("says to sign in, keeps the link, and carries on once it can", async () => {
    setUrl(`?request=${REQUEST_ID}`);
    let asked = 0;
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      if (url.includes("/kmindex/requests/")) {
        asked += 1;
        if (asked === 1)
          return {
            json: (): Promise<unknown> =>
              Promise.reject(new MockHTTPError(403, SIGN_IN)),
          };
        return jsonOf({
          job_id: null,
          status: "queued",
          tool_request_id: REQUEST_ID,
        });
      }
      return jsonOf(RESULTS);
    });

    const { result } = await renderSettled();
    await advance(0);

    expect(result.current.pollWarning).toBe(SIGN_IN);
    expect(result.current.error).toBeNull();
    expect(result.current.pendingRequestId).toBe(REQUEST_ID);
    expect(new URLSearchParams(window.location.search).get("request")).toBe(
      REQUEST_ID
    );

    await advance(60000);
    expect(result.current.pollWarning).toBeNull();
    expect(result.current.pendingRequestId).toBe(REQUEST_ID);
  });
});

describe("a search held while Galaxy isn't answering", () => {
  const HOLD_ID = "0b9f6a52-1c3e-4c5e-9d1a-2f0e8b7c6d5a";
  const HELD_REQUEST_ID = "f2a1c0de9b8a7766";
  const SUBMISSION = {
    indexes: ["GENOMIC_BCT"],
    sequence: ">q\nACGT",
    threshold: 0.5,
    zvalue: 6,
  };

  /**
   * Answer each poll of the hold in turn; the last answer repeats. Requests
   * and job status answer as Galaxy would once it has the search.
   * @param answers - One per hold poll.
   */
  function holdAnswers(answers: unknown[]): void {
    let asked = 0;
    mockKy.get.mockImplementation((url: string) => {
      if (url.includes("/kmindex/indexes")) return jsonOf(INDEXES);
      if (url.includes("/kmindex/holds/")) {
        const answer = answers[Math.min(asked, answers.length - 1)];
        asked += 1;
        return answer instanceof Error
          ? {
              json: (): Promise<unknown> => Promise.reject(answer),
            }
          : jsonOf(answer);
      }
      if (url.includes("/kmindex/requests/"))
        return jsonOf({
          job_id: JOB_ID,
          status: "submitted",
          tool_request_id: HELD_REQUEST_ID,
        });
      if (url.includes("/status")) return jsonOf(COMPLETE_STATUS);
      return jsonOf(RESULTS);
    });
  }

  const held = { hold_id: HOLD_ID, status: "held" };
  const queued = {
    hold_id: HOLD_ID,
    job_id: null,
    status: "queued",
    tool_request_id: HELD_REQUEST_ID,
  };

  beforeEach(() => {
    mockKy.post.mockReturnValue(
      jsonOf({ hold_id: HOLD_ID, message: "held", status: "held" })
    );
  });

  it("says it's held instead of reporting a failure", async () => {
    holdAnswers([held]);
    const { result } = await renderSettled();

    let settled = false;
    act(() => {
      result.current.submit(SUBMISSION).then(() => {
        settled = true;
      });
    });
    await advance(0);

    expect(result.current.error).toBeNull();
    expect(result.current.isSubmitting).toBe(false);
    expect(result.current.pendingHoldId).toBe(HOLD_ID);
    expect(result.current.pendingRequestId).toBeNull();
    expect(new URLSearchParams(window.location.search).get("hold")).toBe(
      HOLD_ID
    );
    expect(settled).toBe(false);
  });

  it("follows the search into Galaxy's queue and on to its job", async () => {
    holdAnswers([held, queued]);
    const { result } = await renderSettled();

    let submitted: Promise<string | null> = Promise.resolve(null);
    act(() => {
      submitted = result.current.submit(SUBMISSION);
    });
    await advance(120000);

    await expect(submitted).resolves.toBe(JOB_ID);
    expect(result.current.pendingHoldId).toBeNull();
    expect(result.current.pendingRequestId).toBeNull();
    expect(result.current.jobId).toBe(JOB_ID);
    const params = new URLSearchParams(window.location.search);
    expect(params.get("job")).toBe(JOB_ID);
    expect(params.get("hold")).toBeNull();
    expect(params.get("request")).toBeNull();
  });

  it("goes straight to the job when Galaxy made one at once", async () => {
    holdAnswers([{ hold_id: HOLD_ID, job_id: JOB_ID, status: "submitted" }]);
    const { result } = await renderSettled();

    let submitted: Promise<string | null> = Promise.resolve(null);
    act(() => {
      submitted = result.current.submit(SUBMISSION);
    });
    await advance(60000);

    await expect(submitted).resolves.toBe(JOB_ID);
    expect(result.current.jobId).toBe(JOB_ID);
    expect(result.current.pendingHoldId).toBeNull();
  });

  it("picks the wait back up from ?hold= after a reload", async () => {
    setUrl(`?hold=${HOLD_ID}`);
    holdAnswers([held, queued]);

    const { result } = await renderSettled();
    expect(result.current.pendingHoldId).toBe(HOLD_ID);

    await advance(120000);
    expect(result.current.jobId).toBe(JOB_ID);
  });

  it.each([
    ["failed", "couldn't be started"],
    ["expired", "didn't come back"],
  ])("stops with a reason when the hold is %s", async (status, words) => {
    setUrl(`?hold=${HOLD_ID}`);
    holdAnswers([{ hold_id: HOLD_ID, status }]);

    const { result } = await renderSettled();
    await advance(0);

    expect(result.current.pendingHoldId).toBeNull();
    expect(result.current.error).toContain(words);
    expect(new URLSearchParams(window.location.search).get("hold")).toBeNull();
  });

  it("stops when the backend has no such hold", async () => {
    setUrl(`?hold=${HOLD_ID}`);
    holdAnswers([new MockHTTPError(404, "No such held search")]);

    const { result } = await renderSettled();
    await advance(0);

    expect(result.current.pendingHoldId).toBeNull();
    expect(result.current.error).toContain("No such held search");
  });

  it("keeps checking a hold through a failed poll", async () => {
    setUrl(`?hold=${HOLD_ID}`);
    holdAnswers([
      new MockHTTPError(500, "Internal Server Error"),
      held,
      queued,
    ]);

    const { result } = await renderSettled();
    await advance(0);
    expect(result.current.pendingHoldId).toBe(HOLD_ID);
    expect(result.current.error).toBeNull();

    await advance(240000);
    expect(result.current.jobId).toBe(JOB_ID);
  });

  it("says when checks on a hold keep failing, until one answers", async () => {
    setUrl(`?hold=${HOLD_ID}`);
    const down = new MockHTTPError(502, "Bad Gateway");
    holdAnswers([down, down, down, held]);

    const { result } = await renderSettled();
    await advance(0);
    await advance(60000);
    expect(result.current.pollWarning).toBeNull();
    await advance(60000);
    expect(result.current.pollWarning).toContain("still trying");
    expect(result.current.pendingHoldId).toBe(HOLD_ID);

    await advance(60000);
    expect(result.current.pollWarning).toBeNull();
    expect(result.current.pendingHoldId).toBe(HOLD_ID);
  });

  it("is cleared by reset", async () => {
    holdAnswers([held]);
    const { result } = await renderSettled();
    act(() => {
      result.current.submit(SUBMISSION).catch(() => undefined);
    });
    await advance(0);

    act(() => result.current.reset());

    expect(result.current.pendingHoldId).toBeNull();
    expect(new URLSearchParams(window.location.search).get("hold")).toBeNull();
  });
});
