import { expect, test } from "vitest";

import { safeNext } from "./redirect";

test.each(["/account", "/overview?period=7d", "/analytics?period=7d", "/events?status=dead", "/endpoints/1"])("keeps the local path %s", (path) => {
  expect(safeNext(path)).toBe(path);
});

test.each([
  null,
  "",
  "https://evil.example",
  "//evil.example",
  "/\\evil.example",
  "/\t/evil.example",
  "javascript:alert(1)",
  "evil.example",
  // Resolving the dots leaves "//evil.example", which is another site.
  "/.//evil.example",
  "/..//evil.example",
  "/%2e//evil.example",
  "/a/..//evil.example",
  "/.\\/evil.example",
  "/endpoints/..//evil.example",
  // Not pages of the dashboard.
  "/api/v1/auth/me",
  "/login",
  "/endpointsx",
])("refuses %j", (next) => {
  expect(safeNext(next)).toBe("/overview");
});
