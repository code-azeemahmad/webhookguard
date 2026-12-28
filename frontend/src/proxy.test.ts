// @vitest-environment node
import { NextRequest } from "next/server";
import { expect, test, vi } from "vitest";

import { config, contentSecurityPolicy, proxy } from "./proxy";

test("the policy allows nothing unsafe outside development", () => {
  expect(contentSecurityPolicy("n", false)).not.toContain("unsafe");
});

test("the browser may connect to the API's origin and no other", () => {
  expect(contentSecurityPolicy("n", false)).toContain("connect-src 'self';");
  expect(contentSecurityPolicy("n", false, "https://api.example.com")).toContain(
    "connect-src 'self' https://api.example.com;",
  );
});

// Before its script has loaded, a form would send its password to the pages' host.
test("the browser never submits a form by itself", () => {
  expect(contentSecurityPolicy("n", false)).toContain("form-action 'none'");
});

test("the policy uses the configured origin", async () => {
  vi.stubEnv("NEXT_PUBLIC_API_ORIGIN", "https://api.example.com");
  vi.resetModules();

  const answer = (await import("./proxy")).proxy(new NextRequest("http://localhost/login"));

  expect(answer.headers.get("Content-Security-Policy")).toContain("https://api.example.com");
  vi.unstubAllEnvs();
});

// A form sent before its script has loaded would deliver a password.
test.each([
  ["GET", 200],
  ["HEAD", 200],
  ["POST", 405],
  ["PUT", 405],
])("pages are only read: %s gives %i", (method, status) => {
  expect(proxy(new NextRequest("http://localhost/login", { method })).status).toBe(status);
});

test("every page gets its own nonce, and is not cached", () => {
  const answers = [1, 2].map(() => proxy(new NextRequest("http://localhost/login")));
  const policies = answers.map((answer) => answer.headers.get("Content-Security-Policy"));

  expect(policies[0]).toMatch(/script-src 'nonce-[A-Za-z0-9+/]{22}==' 'strict-dynamic'/);
  expect(policies[0]).not.toBe(policies[1]);
  expect(answers[0].headers.get("Cache-Control")).toBe("no-store, no-transform");
});

test.each([
  ["/login", true],
  ["/favicon.ico", true],
  ["/favicon.icoanything", true],
  ["/_next/staticx", true],
  ["/_next/static/chunk.js", false],
])("the policy covers %s: %s", (path, covered) => {
  expect(new RegExp(`^${config.matcher}$`).test(path)).toBe(covered);
});
