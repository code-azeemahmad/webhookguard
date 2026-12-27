import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { Providers } from "@/components/providers";
import type { Bucket, Report } from "@/lib/analytics";
import { fakeApi, ok, refused } from "@/test/server";

import { Analytics } from "./analytics";

let address = "";
const push = vi.fn();
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(address),
  useRouter: () => ({ push }),
}));
beforeEach(() => {
  address = "";
  push.mockClear();
});
afterEach(() => vi.unstubAllGlobals());

const FROM = Date.parse("2026-12-26T10:00:00Z");
const NONE = {
  received: 0,
  delivered: 0,
  dead: 0,
  waiting: 0,
  cancelled: 0,
  retried: 0,
  success_rate: null,
  delivery_time_ms: null,
};
const LATEST = {
  received: 2000,
  delivered: 1997,
  dead: 1,
  waiting: 2,
  cancelled: 0,
  retried: 30,
  success_rate: 1997 / 1998,
  delivery_time_ms: { median: 840, p95: 185_000 },
};

function report(latest: Partial<Bucket> = LATEST, endpoints = [{ endpoint_id: "e1", ...LATEST }]) {
  const buckets = Array.from({ length: 24 }, (_, hour) => ({
    ...NONE,
    ...(hour === 23 && latest),
    starts_at: new Date(FROM + hour * 3_600_000).toISOString(),
  }));
  const received_from = "2026-12-26T10:00:00Z";
  return ok({ period: "24h", received_from, bucket_seconds: 3600, buckets, endpoints } satisfies Report);
}
const ENDPOINTS = { "GET /endpoints": ok([{ id: "e1", name: "Orders" }]) };
const DAY = "GET /analytics/report?period=24h";
const chart = (name: string) => screen.findByRole("slider", { name });

test("a chart can be read with the keyboard, part by part", async () => {
  fakeApi({ ...ENDPOINTS, [DAY]: report() });
  render(<Analytics />, { wrapper: Providers });

  const received = await chart("Received, by state now");
  // Starts with the latest part.
  expect(received).toHaveAttribute(
    "aria-valuetext",
    expect.stringContaining("Delivered: 1,997, Waiting: 2, Failed: 1"),
  );
  received.focus();
  await userEvent.keyboard("{ArrowLeft}");
  expect(received).toHaveAttribute("aria-valuenow", "22");
  expect(received).toHaveAttribute("aria-valuetext", expect.stringContaining("Delivered: 0"));
  await userEvent.keyboard("{Home}{ArrowLeft}");
  expect(received).toHaveAttribute("aria-valuenow", "0");
  await userEvent.keyboard("{End}");
  expect(received).toHaveAttribute("aria-valuenow", "23");
});

test("pointing at a chart shows the values of that part", async () => {
  fakeApi({ ...ENDPOINTS, [DAY]: report() });
  render(<Analytics />, { wrapper: Providers });

  const time = await chart("Delivery time");
  expect(within(time).queryByText("3 min 5 s")).not.toBeInTheDocument();
  fireEvent.pointerMove(time, { clientX: 10_000 });
  expect(within(time).getByText("3 min 5 s")).toBeVisible();
  expect(within(time).getByText("840 ms")).toBeVisible();
  fireEvent.pointerMove(time, { clientX: 0 }); // nothing was delivered then
  expect(within(time).getAllByText("–")).toHaveLength(2);
  fireEvent.pointerLeave(time);
  expect(within(time).queryByText("–")).not.toBeInTheDocument();
});

test("compares endpoints, leads to their events, and has all values in a table", async () => {
  const gone = { endpoint_id: "e9", ...NONE, received: 1, waiting: 1 };
  fakeApi({ ...ENDPOINTS, [DAY]: report(LATEST, [{ endpoint_id: "e1", ...LATEST }, gone as never]) });
  render(<Analytics />, { wrapper: Providers });

  const row = (await screen.findByRole("rowheader", { name: "Orders" })).closest("tr")!;
  expect(row).toHaveTextContent("Orders2,0001,997199.9%30 (1.5%)840 ms3 min 5 s");
  const link = within(row).getByRole("link", { name: "1" });
  expect(link).toHaveAttribute(
    "href",
    "/events?received_from=2026-12-26T10%3A00%3A00Z&endpoint_id=e1&status=dead",
  );
  // Nothing finished: no made-up rate.
  const other = screen.getByRole("rowheader", { name: "Deleted endpoint" }).closest("tr")!;
  expect(other).toHaveTextContent("Deleted endpoint100–0––");

  await userEvent.click(screen.getByText("Values of the charts as a table"));
  const values = screen.getByRole("columnheader", { name: "Received between" }).closest("table")!;
  const rows = within(values).getAllByRole("rowheader");
  expect(rows).toHaveLength(24);
  // Also what waits or was cancelled: received, delivered, failed, waiting, cancelled, …
  expect(rows[23]!.closest("tr")).toHaveTextContent(/2,0001,99712099\.9%30 \(1\.5%\)840 ms3 min 5 s$/);
});

test("says so where there is nothing to draw", async () => {
  const fine = { ...LATEST, dead: 0, retried: 0, delivery_time_ms: null };
  fakeApi({ ...ENDPOINTS, [DAY]: report(fine) });
  render(<Analytics />, { wrapper: Providers });
  expect(await screen.findByText("Nothing failed in this period")).toBeVisible();
  expect(screen.getByText("Nothing needed a retry in this period")).toBeVisible();
  expect(screen.getByText("Nothing with a delivery time in this period")).toBeVisible();
});

test("a period without webhooks has no charts", async () => {
  fakeApi({ ...ENDPOINTS, [DAY]: report({}, []) });
  render(<Analytics />, { wrapper: Providers });
  expect(await screen.findByText("No webhooks were received in this period.")).toBeVisible();
  expect(screen.queryByRole("slider")).not.toBeInTheDocument();
});

test("the period and the endpoint are in the address and keep each other", async () => {
  address = "period=7d&endpoint_id=e1";
  fakeApi({ ...ENDPOINTS, "GET /analytics/report?period=7d&endpoint_id=e1": report() });
  render(<Analytics />, { wrapper: Providers });

  const filter = await screen.findByRole("combobox", { name: "Endpoint" });
  await waitFor(() => expect(filter).toHaveDisplayValue("Orders"));
  expect(screen.getByRole("link", { name: "Last 30 days" })).toHaveAttribute(
    "href",
    "/analytics?period=30d&endpoint_id=e1",
  );
  await userEvent.selectOptions(filter, "All endpoints");
  expect(push).toHaveBeenCalledWith("/analytics?period=7d");
});

test("the charts stay while another period is counted, marked as busy", async () => {
  const month = { "GET /analytics/report?period=30d": report() };
  fakeApi({ ...ENDPOINTS, [DAY]: report(), ...month });
  const { rerender } = render(<Analytics />, { wrapper: Providers });
  const busy = async () => (await chart("Failed")).closest("[aria-busy]");
  expect(await busy()).toHaveAttribute("aria-busy", "false");

  let answer = () => {};
  const first = globalThis.fetch;
  vi.stubGlobal("fetch", async (...args: Parameters<typeof fetch>) => {
    await new Promise<void>((resolve) => (answer = resolve));
    return first(...args);
  });
  address = "period=30d";
  rerender(<Analytics />);
  expect(await busy()).toHaveAttribute("aria-busy", "true");
  // Never the old figures under a new date.
  expect(screen.queryByText(/^As of/)).not.toBeInTheDocument();
  answer();
  await waitFor(async () => expect(await busy()).toHaveAttribute("aria-busy", "false"));
});

test("too many webhooks: says what to do", async () => {
  fakeApi({
    ...ENDPOINTS,
    [DAY]: refused(422, "PERIOD_TOO_LARGE", "Choose a shorter one."),
  });
  render(<Analytics />, { wrapper: Providers });
  expect(await screen.findByText("Choose a shorter one.")).toBeVisible();
});

test("a tap shows the tapped part, also after the finger has left", async () => {
  fakeApi({ ...ENDPOINTS, [DAY]: report() });
  render(<Analytics />, { wrapper: Providers });
  const received = await chart("Received, by state now");

  // What a browser sends for a tap, in this order.
  fireEvent.pointerDown(received, { pointerType: "touch", clientX: 100 });
  fireEvent.pointerLeave(received, { pointerType: "touch" });
  fireEvent.focus(received);
  expect(received).toHaveAttribute("aria-valuenow", "2");
  fireEvent.blur(received);
  expect(within(received).queryByText("Delivered")).not.toBeInTheDocument();
});

test("leaves the browser's shortcuts alone", async () => {
  fakeApi({ ...ENDPOINTS, [DAY]: report() });
  render(<Analytics />, { wrapper: Providers });
  const received = await chart("Received, by state now");
  expect(fireEvent.keyDown(received, { key: "ArrowLeft", altKey: true })).toBe(true);
  expect(fireEvent.keyDown(received, { key: "ArrowLeft" })).toBe(false);
});

test("one waiting and one failed webhook among thousands do not cover each other", async () => {
  fakeApi({ ...ENDPOINTS, [DAY]: report() });
  render(<Analytics />, { wrapper: Providers });
  const received = await chart("Received, by state now");
  // Each path starts at its bottom, goes up v + the rounding, and has a gap to the next.
  const segments = [...received.querySelectorAll("path")].map((path) => {
    const [, bottom, up, round] = /^M\S+ (\S+)v(\S+)q0 (\S+)/.exec(path.getAttribute("d")!)!.map(Number);
    return { bottom: bottom!, top: bottom! + up! + round! };
  });
  expect(segments).toHaveLength(3);
  for (const [index, { bottom, top }] of segments.entries()) {
    expect(bottom - top).toBeGreaterThanOrEqual(2);
    if (index) expect(segments[index - 1]!.top - bottom).toBeCloseTo(2);
  }
});

test("says so when the names of the endpoints cannot be loaded", async () => {
  fakeApi({ "GET /endpoints": refused(403, "NO", "No names today."), [DAY]: report() });
  render(<Analytics />, { wrapper: Providers });
  expect(await screen.findByText("No names today.")).toBeVisible();
});

test("a failed new period does not show the old figures", async () => {
  fakeApi({
    ...ENDPOINTS,
    [DAY]: report(),
    "GET /analytics/report?period=30d": refused(422, "PERIOD_TOO_LARGE", "Choose a shorter one."),
  });
  const { rerender } = render(<Analytics />, { wrapper: Providers });
  await chart("Failed");
  address = "period=30d";
  rerender(<Analytics />);
  expect(await screen.findByText("Choose a shorter one.")).toBeVisible();
  expect(screen.queryByRole("slider")).not.toBeInTheDocument();
});
