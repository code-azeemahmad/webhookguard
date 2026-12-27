import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { Providers } from "@/components/providers";
import type { Overview as Figures } from "@/lib/overview";
import { fakeApi, ok, refused } from "@/test/server";

import { Overview } from "./overview";

let address = "";
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(address) }));
beforeEach(() => {
  address = "";
});
afterEach(() => vi.unstubAllGlobals());

const FIGURES: Figures = {
  period: "24h",
  received_from: "2026-12-26T10:00:00Z",
  received: 12345,
  delivered: 9999,
  dead: 1,
  waiting: 2340,
  cancelled: 5,
  retried: 40,
  success_rate: 0.9999,
  delivery_time_ms: { median: 840, p95: 185_000 },
};
const EVENT = {
  id: "0f8fad5b-d9cb-469f-a165-70867728950e",
  endpoint_id: "e1",
  status: "delivered",
  generation: 1,
  attempt_count: 1,
  next_attempt_at: null,
  last_error: null,
  signature_verified: false,
  received_at: "2026-12-26T10:00:00Z",
  delivered_at: "2026-12-26T10:00:01Z",
};
const USAGE = {
  "GET /usage": ok({
    day: "2026-12-26",
    resets_at: "2026-12-27T00:00:00Z",
    events: { used: 12, limit: 10_000 },
    bytes: { used: 34_000, limit: 50_000_000 },
  }),
};
const RECENT = "GET /events?limit=5";
const page = (items: unknown[]) => ok(items, { pagination: { next_cursor: null } });
const ENDPOINTS = { "GET /endpoints": ok([{ id: "e1", name: "Orders" }]) };
const DAY = "GET /analytics/overview?period=24h";

const figure = (name: string) => screen.getByText(name, { selector: "dt" }).parentElement!;

test("shows the figures, and leads to the events behind them", async () => {
  fakeApi({ ...USAGE, ...ENDPOINTS, [DAY]: ok(FIGURES), [RECENT]: page([EVENT]) });
  render(<Overview />, { wrapper: Providers });

  await screen.findByText("Success rate");
  // Rounded down: one failure is not "100%".
  expect(within(figure("Success rate")).getByText("99.9%")).toBeVisible();
  expect(within(figure("Delivery time")).getByText("840 ms")).toBeVisible();
  expect(figure("Delivery time")).toHaveTextContent("95% within 3 min 5 s");
  expect(within(figure("Waiting")).getByText("2,340")).toBeVisible();
  expect(figure("Waiting")).toHaveTextContent("Also 5 cancelled");

  const since = "received_from=2026-12-26T10%3A00%3A00Z";
  const link = (name: string) => within(figure(name)).getByRole("link").getAttribute("href");
  expect(link("Received")).toBe(`/events?${since}`);
  expect(link("Delivered")).toBe(`/events?${since}&status=delivered`);
  expect(link("Failed")).toBe(`/events?${since}&status=dead`);
  expect(await screen.findByText("Orders")).toBeVisible();
});

test("asks for the period in the address, and takes another value for the last 24 hours", async () => {
  address = "period=30d";
  fakeApi({
    ...USAGE,
    ...ENDPOINTS,
    "GET /analytics/overview?period=30d": ok({ ...FIGURES, period: "30d", received: 7 }),
    [DAY]: ok(FIGURES),
    [RECENT]: page([]),
  });
  const { rerender } = render(<Overview />, { wrapper: Providers });
  expect(await screen.findByText("7", { selector: "a" })).toBeVisible();
  expect(screen.getByRole("link", { current: true })).toHaveTextContent("Last 30 days");

  address = "period=1y";
  rerender(<Overview />);
  expect(await screen.findByText("12,345")).toBeVisible();
  expect(screen.getByRole("link", { current: true })).toHaveTextContent("Last 24 hours");
});

test("a new account sees no made-up rate, and what to do first", async () => {
  const none = { received: 0, delivered: 0, dead: 0, waiting: 0, cancelled: 0 };
  fakeApi({
    ...USAGE,
    "GET /endpoints": ok([]),
    [DAY]: ok({ ...FIGURES, ...none, success_rate: null, delivery_time_ms: null }),
    [RECENT]: page([]),
  });
  render(<Overview />, { wrapper: Providers });

  expect(await screen.findByRole("link", { name: "Create endpoint" })).toBeVisible();
  expect(await screen.findByText("Nothing finished yet")).toBeVisible();
  expect(screen.getByText("Nothing delivered yet")).toBeVisible();
  expect(screen.queryByText(/NaN|100%|0%/)).not.toBeInTheDocument();
});

test("explains why delivered webhooks may have no delivery time", async () => {
  fakeApi({
    ...USAGE,
    ...ENDPOINTS,
    [DAY]: ok({ ...FIGURES, delivered: 5, delivery_time_ms: null }),
    [RECENT]: page([EVENT]),
  });
  render(<Overview />, { wrapper: Providers });
  expect(await screen.findByText(/Only replayed webhooks were delivered/)).toBeVisible();
  expect(screen.queryByText("Nothing delivered yet")).not.toBeInTheDocument();
});

test("a first webhook appears in the figures without a reload", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    const api = fakeApi({
    ...USAGE,
      ...ENDPOINTS,
      [DAY]: ok({ ...FIGURES, received: 0 }),
      [RECENT]: page([]),
    });
    render(<Overview />, { wrapper: Providers });
    expect(await screen.findByText("0", { selector: "a" })).toBeVisible();

    api.handlers[DAY] = ok({ ...FIGURES, received: 1 });
    api.handlers[RECENT] = page([EVENT]);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await screen.findByText("Orders")).toBeVisible();
    expect(within(figure("Received")).getByText("1")).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

test("the events are shown even if the figures cannot be loaded, which can be tried again", async () => {
  const api = fakeApi({
    ...USAGE,
    ...ENDPOINTS,
    [DAY]: refused(500, "INTERNAL_ERROR", "Something went wrong."),
    [RECENT]: page([EVENT]),
  });
  render(<Overview />, { wrapper: Providers });
  expect(await screen.findByText("Orders")).toBeVisible();
  expect(await screen.findByText("Something went wrong.", {}, { timeout: 5000 })).toBeVisible();

  api.handlers[DAY] = ok(FIGURES);
  await userEvent.click(screen.getByRole("button", { name: /try again/i }));
  expect(await screen.findByText("99.9%")).toBeVisible();
});
