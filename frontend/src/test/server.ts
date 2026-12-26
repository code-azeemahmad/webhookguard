import { afterEach, expect, vi } from "vitest";

type Answer = { status?: number; body: unknown };
type Handler = Answer | ((body: unknown) => Answer);

export const ok = (data: unknown, extra: object = {}): Answer => ({
  body: { success: true, data, ...extra },
});
export const refused = (status: number, code: string, message = code, details?: object[]): Answer => ({
  status,
  body: { success: false, error: { code, message, details } },
});

const unexpected: string[] = [];
// Throwing is not enough: the app takes it for a network failure and shows an error.
afterEach(() => expect(unexpected.splice(0)).toEqual([]));

/** Answers requests by "METHOD /path". An unexpected request fails the test. */
export function fakeApi(handlers: Record<string, Handler>) {
  const calls: { request: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const request = `${init.method} ${url.replace("/api/v1", "")}`;
    const body: unknown = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ request, body });
    const handler = handlers[request];
    if (!handler) {
      unexpected.push(request);
      throw new Error(`unexpected request: ${request}`);
    }
    const answer = typeof handler === "function" ? handler(body) : handler;
    return new Response(JSON.stringify(answer.body), { status: answer.status ?? 200 });
  });
  return { calls, handlers };
}
