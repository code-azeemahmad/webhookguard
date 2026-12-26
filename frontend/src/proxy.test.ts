// @vitest-environment node
import { NextRequest } from "next/server";
import { expect, test } from "vitest";

import { contentSecurityPolicy, proxy } from "./proxy";

test("the policy allows nothing unsafe outside development", () => {
  expect(contentSecurityPolicy("n", false)).not.toContain("unsafe");
});

test("every page gets its own nonce, and is not cached", () => {
  const answers = [1, 2].map(() => proxy(new NextRequest("http://localhost/login")));
  const policies = answers.map((answer) => answer.headers.get("Content-Security-Policy"));

  expect(policies[0]).toMatch(/script-src 'nonce-[A-Za-z0-9+/]{22}==' 'strict-dynamic'/);
  expect(policies[0]).not.toBe(policies[1]);
  expect(answers[0].headers.get("Cache-Control")).toBe("no-store");
});
