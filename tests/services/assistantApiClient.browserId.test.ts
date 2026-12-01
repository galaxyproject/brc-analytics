import type * as ApiClientModule from "@repo/shared/services/api-client/api-client";
import type * as AssistantApiClientModule from "@repo/shared/services/assistant-api-client";
import type * as AssistantBrowserIdModule from "@repo/shared/services/assistant-browser-id";

// The client is imported fresh in each test, together with
// assistant-browser-id, which holds the page's one /info request at module
// level and which both share.
const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("ky", () => ({
  __esModule: true,
  default: { create: (): unknown => ({ get: mockGet, post: mockPost }) },
}));

type Client = typeof AssistantApiClientModule.assistantAPIClient;

interface Modules {
  apiClient: typeof ApiClientModule.apiClient;
  client: Client;
  forgetBrowserId: () => void;
}

/**
 * Import the client with no /info request made yet.
 * @returns The assistant API client.
 */
function freshClient(): Client {
  return freshModules().client;
}

/**
 * Import the clients, and the sign-out hook that shares their /info request,
 * with no /info request made yet.
 * @returns The API clients and `forgetBrowserId`.
 */
function freshModules(): Modules {
  let modules: Modules | undefined;
  jest.isolateModules(() => {
    modules = {
      apiClient: jest.requireActual<typeof ApiClientModule>(
        "@repo/shared/services/api-client/api-client"
      ).apiClient,
      client: jest.requireActual<typeof AssistantApiClientModule>(
        "@repo/shared/services/assistant-api-client"
      ).assistantAPIClient,
      forgetBrowserId: jest.requireActual<typeof AssistantBrowserIdModule>(
        "@repo/shared/services/assistant-browser-id"
      ).forgetBrowserId,
    };
  });
  return modules as Modules;
}

/**
 * A ky response whose JSON resolves (or rejects) when the test says so.
 * @returns The response and controls for it.
 */
function deferredResponse(): {
  reject: (error: Error) => void;
  resolve: (value: unknown) => void;
  response: { json: () => Promise<unknown> };
} {
  let resolve: (value: unknown) => void = () => undefined;
  let reject: (error: Error) => void = () => undefined;
  const promise = new Promise<unknown>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { reject, resolve, response: { json: () => promise } };
}

const INFO = { available: true, model: "m", provider: "p" };

/**
 * Let every pending promise callback run.
 * @returns Promise resolving on the next task.
 */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

describe("assistant client and the browser id cookie", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPost.mockReset();
    mockPost.mockReturnValue({ json: () => Promise.resolve({}) });
  });

  test("a chat waits for /info before it is sent", async () => {
    const info = deferredResponse();
    mockGet.mockReturnValue(info.response);
    const client = freshClient();

    const chat = client.assistantChat({ message: "hi" });
    await Promise.resolve();
    expect(mockPost).not.toHaveBeenCalled();

    info.resolve(INFO);
    await chat;
    expect(mockPost).toHaveBeenCalledWith("assistant/chat", expect.anything());
  });

  test("a Logan session waits for /info before it is created", async () => {
    const info = deferredResponse();
    mockGet.mockReturnValue(info.response);
    const client = freshClient();

    const created = client.assistantCreateSession({ logan_job_id: "j1" });
    await Promise.resolve();
    expect(mockPost).not.toHaveBeenCalled();

    info.resolve(INFO);
    await created;
    expect(mockPost).toHaveBeenCalledWith(
      "assistant/session",
      expect.anything()
    );
  });

  test("opening a saved analysis waits for /info before it is sent", async () => {
    const info = deferredResponse();
    mockGet.mockReturnValue(info.response);
    const { apiClient } = freshModules();

    const opened = apiClient.openSavedAnalysis("a1");
    await Promise.resolve();
    expect(mockPost).not.toHaveBeenCalled();

    info.resolve(INFO);
    await opened;
    expect(mockPost).toHaveBeenCalledWith("saved_analyses/a1/open");
  });

  test("the page's /info is fetched once and shared", async () => {
    mockGet.mockReturnValue({ json: () => Promise.resolve(INFO) });
    const client = freshClient();

    await Promise.all([
      client.assistantInfo(),
      client.assistantChat({ message: "hi" }),
      client.assistantChat({ message: "again" }),
    ]);

    expect(mockGet).toHaveBeenCalledTimes(1);
  });

  test("after sign-out, a chat waits for a fresh /info", async () => {
    mockGet.mockReturnValueOnce({ json: () => Promise.resolve(INFO) });
    const { client, forgetBrowserId } = freshModules();
    await client.assistantChat({ message: "hi" });

    forgetBrowserId();
    const info = deferredResponse();
    mockGet.mockReturnValueOnce(info.response);
    const chat = client.assistantChat({ message: "again" });
    await settle();
    expect(mockGet).toHaveBeenCalledTimes(2);
    expect(mockPost).toHaveBeenCalledTimes(1);

    info.resolve(INFO);
    await chat;
    expect(mockPost).toHaveBeenCalledTimes(2);
  });

  test("after sign-out, a fresh /info waits for one still in flight", async () => {
    // The earlier response still sets the cookie; landing after the fresh one
    // it would overwrite the id the next session is bound under.
    const earlier = deferredResponse();
    mockGet.mockReturnValueOnce(earlier.response);
    const { client, forgetBrowserId } = freshModules();
    void client.assistantInfo();

    forgetBrowserId();
    mockGet.mockReturnValueOnce({ json: () => Promise.resolve(INFO) });
    const chat = client.assistantChat({ message: "hi" });
    await settle();
    expect(mockGet).toHaveBeenCalledTimes(1);

    earlier.resolve(INFO);
    await chat;
    expect(mockGet).toHaveBeenCalledTimes(2);
    expect(mockPost).toHaveBeenCalledTimes(1);
  });

  test("sign-out before any /info leaves the next chat to fetch one", async () => {
    mockGet.mockReturnValue({ json: () => Promise.resolve(INFO) });
    const { client, forgetBrowserId } = freshModules();

    forgetBrowserId();
    await client.assistantChat({ message: "hi" });

    expect(mockGet).toHaveBeenCalledTimes(1);
    expect(mockPost).toHaveBeenCalledTimes(1);
  });

  test("an /info dropped at sign-out that fails leaves the fresh one shared", async () => {
    const earlier = deferredResponse();
    mockGet.mockReturnValueOnce(earlier.response);
    mockGet.mockReturnValue({ json: () => Promise.resolve(INFO) });
    const { client, forgetBrowserId } = freshModules();
    const held = client.assistantInfo().catch(() => undefined);

    forgetBrowserId();
    const first = client.assistantChat({ message: "hi" });
    earlier.reject(new Error("offline"));
    await held;
    await settle();
    const second = client.assistantChat({ message: "again" });
    await Promise.all([first, second]);

    expect(mockGet).toHaveBeenCalledTimes(2);
    expect(mockPost).toHaveBeenCalledTimes(2);
  });

  test("a failed /info lets the chat through and is fetched again next time", async () => {
    mockGet.mockReturnValueOnce({
      json: () => Promise.reject(new Error("offline")),
    });
    mockGet.mockReturnValue({ json: () => Promise.resolve(INFO) });
    const client = freshClient();

    await client.assistantChat({ message: "hi" });
    expect(mockPost).toHaveBeenCalledTimes(1);

    await expect(client.assistantInfo()).resolves.toEqual(INFO);
    expect(mockGet).toHaveBeenCalledTimes(2);
  });
});
