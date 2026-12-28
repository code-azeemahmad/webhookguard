// @vitest-environment node
import { expect, test, vi } from "vitest";

import front from "../front/public/_worker.js";

function visit(url: string) {
  const fetch = vi.fn(async () => new Response("page"));
  return { fetch, answer: front.fetch(new Request(url), { DASHBOARD: { fetch } }) };
}

test("hands requests for our own name to the dashboard, unchanged", async () => {
  const { fetch, answer } = visit("https://app.example.com/login?a=1");

  expect(await (await answer).text()).toBe("page");
  expect(fetch).toHaveBeenCalledWith(
    expect.objectContaining({ url: "https://app.example.com/login?a=1" }),
  );
});

// Every deployment is also reachable there, and nobody could sign in.
test.each(["https://x.pages.dev/login", "https://abc123.x.pages.dev/"])("%s is nothing", async (url) => {
  const { fetch, answer } = visit(url);

  expect((await answer).status).toBe(404);
  expect(fetch).not.toHaveBeenCalled();
});
