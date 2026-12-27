import { render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { Providers } from "@/components/providers";
import { fakeApi, ok } from "@/test/server";

import { UsageToday } from "./usage";

afterEach(() => vi.unstubAllGlobals());

const show = (events: number, bytes: number, last_refused_at: string | null = null) => {
  fakeApi({
    "GET /usage": ok({
      day: "2026-12-27",
      resets_at: "2026-12-28T00:00:00Z",
      events: { used: events, limit: 10_000 },
      bytes: { used: bytes, limit: 50_000_000 },
      last_refused_at,
    }),
  });
  render(<UsageToday />, { wrapper: Providers });
};

test("shows what is used, without a warning", async () => {
  show(7_999, 1_250_000);
  expect(await screen.findByText("7,999 of 10,000")).toBeVisible();
  expect(screen.getByText("1.3 of 50 MB")).toBeVisible();
  expect(screen.getByText("(79.9%)")).toBeVisible();
  expect(screen.queryByText(/close to today’s limit/)).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("warns from 80% of either limit", async () => {
  show(10, 40_000_000);
  expect(await screen.findByText(/close to today’s limit/)).toBeVisible();
});

test("says below 100% that large webhooks were refused", async () => {
  show(60, 49_500_000, "2026-12-27T14:05:00Z");
  expect(await screen.findByRole("alert")).toHaveTextContent("Webhooks were refused today");
  expect(screen.queryByText(/close to today’s limit/)).not.toBeInTheDocument();
});

test("says at 100% that webhooks are refused", async () => {
  show(10_000, 10);
  expect(await screen.findByRole("alert")).toHaveTextContent("New webhooks are refused until");
  expect(screen.queryByText(/close to today’s limit/)).not.toBeInTheDocument();
});
