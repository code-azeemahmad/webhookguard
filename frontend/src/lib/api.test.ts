import { afterEach, expect, test, vi } from "vitest";

import { ApiError, errorMessage, request, requestPage } from "./api";

function answer(status: number, body: unknown, headers: Record<string, string> = {}) {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  const fetchMock = vi.fn(async () => new Response(text, { status, headers }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.resetModules();
});

test("calls the API on its own origin, with the session cookie", async () => {
  vi.stubEnv("NEXT_PUBLIC_API_ORIGIN", "https://api.example.com");
  vi.resetModules();
  const fetchMock = answer(200, { success: true, data: null });

  await (await import("./api")).request("GET", "/auth/me");

  expect(fetchMock).toHaveBeenCalledWith(
    "https://api.example.com/api/v1/auth/me",
    expect.objectContaining({ credentials: "include" }),
  );
});

test("sends JSON to the same origin and returns the data", async () => {
  const fetchMock = answer(201, { success: true, data: { id: "1" } });

  expect(await request("POST", "/endpoints", { name: "a" })).toEqual({ id: "1" });
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/endpoints",
    expect.objectContaining({ method: "POST", credentials: "include", body: '{"name":"a"}' }),
  );
});

test("returns a page with its cursor", async () => {
  answer(200, { success: true, data: [1, 2], pagination: { next_cursor: "c" } });

  expect(await requestPage("/events")).toEqual({ items: [1, 2], nextCursor: "c" });
});

test("turns an API error into an ApiError", async () => {
  answer(
    409,
    { success: false, error: { code: "EVENT_IN_PROGRESS", message: "Still being delivered." } },
    { "X-Request-ID": "abc" },
  );

  const error = await request("POST", "/events/1/replay").catch((e: unknown) => e);

  expect(error).toBeInstanceOf(ApiError);
  expect(error).toMatchObject({ status: 409, code: "EVENT_IN_PROGRESS", requestId: "abc" });
  expect(errorMessage(error)).toBe("Still being delivered.");
});

test("copes with an answer that is not JSON", async () => {
  answer(502, "<html>Bad gateway</html>");

  const error = await request("GET", "/auth/me").catch((e: unknown) => e);

  expect(error).toMatchObject({ status: 502, code: "UNEXPECTED" });
  expect(errorMessage(error)).not.toContain("<html>");
});

test("does not take a page of HTML for a success", async () => {
  answer(200, "<html></html>");

  await expect(request("GET", "/auth/me")).rejects.toMatchObject({ code: "UNEXPECTED" });
});

test("says how long to wait after too many requests", async () => {
  answer(
    429,
    { success: false, error: { code: "RATE_LIMITED", message: "Too many requests." } },
    { "Retry-After": "42" },
  );

  const error = await request("GET", "/events").catch((e: unknown) => e);

  expect(errorMessage(error)).toBe("Too many requests. Try again in 42 seconds.");
});

test("explains a connection failure", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

  const error = await request("GET", "/auth/me").catch((e: unknown) => e);

  expect(errorMessage(error)).toMatch(/cannot be reached/);
});
