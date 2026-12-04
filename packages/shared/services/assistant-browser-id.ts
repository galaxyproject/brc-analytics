import type { AssistantInfoResponse } from "@repo/shared/services/api-client/types";

// The page's one /info request, which also issues the browser id cookie. Kept
// apart from the assistant client so sign-out can drop it without loading ky.
let infoRequest: Promise<AssistantInfoResponse> | null = null;

// The request dropped at sign-out. Its response still sets the cookie, so the
// next /info waits for it rather than racing it for the browser's id.
let forgottenRequest: Promise<unknown> = Promise.resolve();

/**
 * The page's /info request, started with `request` if none is held. A failed
 * request is dropped, so the next call starts another.
 * @param request - Sends the /info request.
 * @returns Promise resolving to assistant info.
 */
export function fetchInfoOnce(
  request: () => Promise<AssistantInfoResponse>
): Promise<AssistantInfoResponse> {
  if (!infoRequest) {
    const started = forgottenRequest.then(request);
    infoRequest = started;
    started.catch(() => {
      if (infoRequest === started) infoRequest = null;
    });
  }
  return infoRequest;
}

/**
 * Drop the held /info request, so the next request that binds a session waits
 * for a fresh browser id. Call after the sign-out request.
 */
export function forgetBrowserId(): void {
  if (infoRequest) forgottenRequest = infoRequest.catch(() => undefined);
  infoRequest = null;
}
