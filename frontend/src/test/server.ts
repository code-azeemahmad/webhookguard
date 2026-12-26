import { vi } from "vitest";

type Answer = { status?: number; body: unknown };
type Handler = Answer | ((body: unknown) => Answer);

export const ok = (data: unknown, extra: object = {}): Answer => ({
  body: { success: true, data, ...extra },
});
export const refused = (status: number, code: string, message = code): Answer => ({
  status,
  body: { success: false, error: { code, message } },
});

/** Answers requests by "METHOD /path". An unexpected request fails the test. */
export function fakeApi(handlers: Record<string, Handler>) {
  const calls: { request: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const request = `${init.method} ${url.replace("/api/v1", "")}`;
    const body: unknown = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ request, body });
    const handler = handlers[request];
    if (!handler) throw new Error(`unexpected request: ${request}`);
    const answer = typeof handler === "function" ? handler(body) : handler;
    return new Response(JSON.stringify(answer.body), { status: answer.status ?? 200 });
  });
  return { calls, handlers };
}
