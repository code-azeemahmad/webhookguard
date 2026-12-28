import { expect, test } from "vitest";

import { parseApiOrigin } from "./api-origin";

test("without a setting the API is on the dashboard's own origin", () => {
  expect(parseApiOrigin(undefined)).toBe("");
  expect(parseApiOrigin("")).toBe("");
});

test("accepts a bare https origin", () => {
  expect(parseApiOrigin("https://api.example.com")).toBe("https://api.example.com");
});

// The value becomes part of the content security policy.
test.each([
  "http://api.example.com",
  "https://api.example.com/",
  "https://api.example.com/v1",
  "https://user@api.example.com",
  "https://a.example.com; script-src *",
  "https://a.example.com;x",
  "https://*.example.com",
  "https://localhost",
  "api.example.com",
  "*",
])("refuses %s", (value) => {
  expect(() => parseApiOrigin(value)).toThrow("NEXT_PUBLIC_API_ORIGIN");
});
