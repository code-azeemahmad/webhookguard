import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { Providers } from "@/components/providers";
import type { Attempt, Event, EventDetail as Detail } from "@/lib/events";
import { fakeApi, ok, refused } from "@/test/server";

import { EventDetail } from "./event-detail";
import { EventList } from "./event-list";
import { addressOf, filtersFrom, fromLocalField, toLocalField } from "./filters";
import { duration, errorText } from "./wording";

const router = { push: vi.fn() };
let address = "";
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useSearchParams: () => new URLSearchParams(address),
}));
beforeEach(() => {
  address = "";
});
afterEach(() => {
  vi.unstubAllGlobals();
  router.push.mockReset();
});

const ID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const EVENT: Event = {
  id: ID,
  endpoint_id: "e1",
  status: "dead",
  generation: 1,
  attempt_count: 2,
  next_attempt_at: null,
  last_error: "http_503",
  signature_verified: false,
  received_at: "2026-12-26T10:00:00Z",
  delivered_at: null,
};
const DETAIL: Detail = {
  ...EVENT,
  method: "POST",
  content_type: "application/json",
  request: {
    query_string: "",
    headers: [
      ["x-note", "<img src=x onerror=alert(1)>"],
      ["x-note", "second"],
    ],
    body: { encoding: "utf-8", content: '{"a":"<script>"}', size: 1234567, truncated: true },
  },
};
const FAILED: Attempt = {
  id: "a1",
  generation: 1,
  attempt_number: 1,
  status: "failed",
  http_status_code: 503,
  duration_ms: 840,
  error_type: "http_status",
  started_at: "2026-12-26T10:00:00Z",
  completed_at: "2026-12-26T10:00:01Z",
  response: { headers: [["server", "nginx"]], body_excerpt: "busy" },
};
const SECOND: Attempt = {
  ...FAILED,
  id: "a2",
  attempt_number: 2,
  http_status_code: null,
  error_type: "timeout",
  started_at: "2026-12-26T10:01:36Z",
  response: { headers: [], body_excerpt: null },
};
const page = (items: unknown[], next: string | null = null) =>
  ok(items, { pagination: { next_cursor: next } });
const ENDPOINTS = { "GET /endpoints": ok([{ id: "e1", name: "Orders" }]) };
const ATTEMPTS = `GET /events/${ID}/attempts?limit=100`;

async function showDetail(event: Detail, attempts: Attempt[], more = {}) {
  const api = fakeApi({
    ...ENDPOINTS,
    [`GET /events/${ID}`]: ok(event),
    [ATTEMPTS]: page(attempts),
    ...more,
  });
  render(<EventDetail id={ID} />, { wrapper: Providers });
  await screen.findByRole("heading", { name: "Event" });
  await waitFor(() => expect(screen.queryByText("Loading attempts…")).not.toBeInTheDocument());
  return api;
}

test("lists events with their endpoint, state and last error, and loads older ones", async () => {
  const older = { ...EVENT, id: ID.replace("0f8f", "1111"), endpoint_id: "gone" };
  fakeApi({
    ...ENDPOINTS,
    "GET /events": page([EVENT], "c+1"),
    "GET /events?cursor=c%2B1": page([older]),
  });
  render(<EventList />, { wrapper: Providers });

  const row = (await screen.findByRole("link", { name: ID })).closest("tr")!;
  expect(await within(row).findByText("Orders")).toBeVisible();
  expect(within(row).getByText("Failed")).toBeVisible();
  expect(within(row).getByText("The destination answered 503")).toBeVisible();

  await userEvent.click(screen.getByRole("button", { name: "Show older events" }));
  expect(await screen.findByText("Deleted endpoint")).toBeVisible();
  expect(screen.getByRole("link", { name: ID })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Show older events" })).not.toBeInTheDocument();
});

test("takes the filters from the address and puts new ones there", async () => {
  address = "status=dead&endpoint_id=e1&unknown=1";
  fakeApi({ ...ENDPOINTS, "GET /events?status=dead&endpoint_id=e1": page([]) });
  render(<EventList />, { wrapper: Providers });

  expect(await screen.findByText("No event matches these filters.")).toBeVisible();
  await screen.findByRole("option", { name: "Orders" });
  expect(screen.getByLabelText("Endpoint")).toHaveValue("e1");

  await userEvent.selectOptions(screen.getByLabelText("Status"), "delivered");
  await userEvent.click(screen.getByRole("button", { name: "Filter" }));
  expect(router.push).toHaveBeenCalledWith("/events?status=delivered&endpoint_id=e1");
});

test("the filters follow the address and keep the focus", async () => {
  fakeApi({ ...ENDPOINTS, "GET /events": page([]), "GET /events?status=dead": page([]) });
  const { rerender } = render(<EventList />, { wrapper: Providers });
  const from = screen.getByLabelText(/Received from/);
  fireEvent.change(from, { target: { value: "2026-12-26T10:00" } });
  await screen.findByRole("option", { name: "Orders" });
  expect(from).toHaveValue("2026-12-26T10:00"); // the endpoints arrived meanwhile

  const button = screen.getByRole("button", { name: "Filter" });
  button.focus();
  address = "status=dead";
  rerender(<EventList />);
  expect(screen.getByLabelText("Status")).toHaveValue("dead");
  expect(from).toHaveValue("");
  expect(button).toHaveFocus();
  await screen.findByText("No event matches these filters.");
});

test("promises no attempts while the endpoint is paused", async () => {
  const next_attempt_at = "2026-12-26T12:00:00Z";
  await showDetail({ ...DETAIL, status: "retry_scheduled", next_attempt_at }, [FAILED], {
    "GET /endpoints": ok([{ id: "e1", name: "Orders", status: "paused" }]),
  });

  expect(await screen.findByText(/Held until you resume the endpoint/)).toBeVisible();
  expect(screen.queryByText(/Next attempt planned/)).not.toBeInTheDocument();
});

test("a replay for a paused endpoint is announced as held", async () => {
  await showDetail(DETAIL, [], {
    "GET /endpoints": ok([{ id: "e1", name: "Orders", status: "paused" }]),
  });
  await screen.findByRole("link", { name: "Orders" });

  await userEvent.click(screen.getByRole("button", { name: "Replay" }));

  expect(screen.getByText(/The endpoint is paused/)).toBeVisible();
});

test("an empty list notices the first event by itself", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    const { handlers } = fakeApi({ ...ENDPOINTS, "GET /events": page([]) });
    render(<EventList />, { wrapper: Providers });
    await screen.findByText(/No events yet/);
    handlers["GET /events"] = page([EVENT]);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await screen.findByRole("link", { name: ID })).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

test("ignores filters that make no sense", () => {
  const params = new URLSearchParams({ status: "lost", received_from: "soon", endpoint_id: "" });
  expect(filtersFrom(params)).toEqual({});
  // The API wants a time zone.
  expect(filtersFrom(new URLSearchParams({ received_from: "2026-12-26" }))).toEqual({
    received_from: "2026-12-26T00:00:00.000Z",
  });
  expect(addressOf({})).toBe("/events");
});

test("times are entered in the reader's zone and sent with one", () => {
  const moment = fromLocalField("2026-12-26T15:30");
  expect(moment).toBe(new Date(2026, 11, 26, 15, 30).toISOString());
  expect(toLocalField(moment)).toBe("2026-12-26T15:30");
  expect(fromLocalField("")).toBeUndefined();
});

test("opens an event by its ID only", async () => {
  fakeApi({ ...ENDPOINTS, "GET /events": page([]) });
  render(<EventList />, { wrapper: Providers });
  const open = () => userEvent.click(screen.getByRole("button", { name: "Open" }));

  await userEvent.type(screen.getByLabelText("Event ID"), "../endpoints");
  await open();
  expect(screen.getByLabelText("Event ID")).toBeInvalid();
  expect(screen.getByLabelText("Event ID")).toHaveFocus();
  expect(router.push).not.toHaveBeenCalled();

  await userEvent.clear(screen.getByLabelText("Event ID"));
  await userEvent.type(screen.getByLabelText("Event ID"), ` ${ID.toUpperCase()} `);
  await open();
  expect(router.push).toHaveBeenCalledWith(`/events/${ID}`);
});

test("a failed list is not shown as an empty one", async () => {
  fakeApi({ ...ENDPOINTS, "GET /events": refused(429, "RATE_LIMITED", "Too many requests.") });
  render(<EventList />, { wrapper: Providers });

  expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests.");
  expect(screen.queryByText(/No events yet/)).not.toBeInTheDocument();
});

test("tells the story of the attempts in order, with the waits", async () => {
  await showDetail(DETAIL, [FAILED, SECOND]);

  const [first, second] = screen.getAllByRole("listitem");
  expect(first).toHaveTextContent("Attempt 1: Failed");
  expect(first).toHaveTextContent("The destination answered 503.");
  expect(first).toHaveTextContent("took 840 ms");
  expect(second).toHaveTextContent("1 min 35 s later");
  expect(second).toHaveTextContent("The destination did not answer in time.");
});

test("shows the next attempt while one is planned", async () => {
  const next_attempt_at = "2026-12-26T12:00:00Z";
  await showDetail({ ...DETAIL, status: "retry_scheduled", next_attempt_at }, [FAILED]);

  expect(screen.getByText(/Next attempt planned for/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Replay" })).not.toBeInTheDocument();
});

test("shows what strangers sent as text only", async () => {
  await showDetail(DETAIL, []);

  expect(screen.getByRole("region", { name: "Body" })).toHaveTextContent('{"a":"<script>"}');
  expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeVisible();
  expect(document.querySelector("img, script")).toBeNull();
  expect(screen.getByText("second")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Body (1,234,567 bytes)" })).toBeVisible();
  expect(screen.getByText("Only the beginning is shown.")).toBeVisible();
});

test("replays after a question, and keeps the history apart", async () => {
  const { calls, handlers } = await showDetail(DETAIL, [FAILED]);
  const held: Attempt = { ...FAILED, id: "a3", generation: 2, status: "started", http_status_code: null };
  handlers[`POST /events/${ID}/replay`] = () => {
    handlers[ATTEMPTS] = page([FAILED, held]);
    handlers[`GET /events/${ID}`] = ok({ ...DETAIL, status: "pending", generation: 2 });
    return ok({ id: ID, status: "pending", generation: 2 });
  };

  await userEvent.click(screen.getByRole("button", { name: "Replay" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.queryByText(/process it twice/)).not.toBeInTheDocument();
  await userEvent.click(dialog.getByRole("button", { name: "Replay event" }));

  expect(await screen.findByRole("heading", { name: "Replay 1" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "First delivery" })).toBeVisible();
  expect(await screen.findByText("Attempt 1: In progress")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Event" })).toHaveFocus();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(calls.filter(({ request }) => request.startsWith("POST"))).toHaveLength(1);
});

test("warns before replaying a delivered event, and says why a replay is refused", async () => {
  await showDetail({ ...DETAIL, status: "delivered" }, [], {
    [`POST /events/${ID}/replay`]: refused(409, "ENDPOINT_DELETED", "The endpoint was deleted."),
  });

  await userEvent.click(screen.getByRole("button", { name: "Replay" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(/process it twice/)).toBeVisible();
  await userEvent.click(dialog.getByRole("button", { name: "Replay event" }));

  expect(await dialog.findByRole("alert")).toHaveTextContent("The endpoint was deleted.");
});

test("asks again while an event is unfinished, and stops when it is done", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    const { calls, handlers } = await showDetail({ ...DETAIL, status: "processing" }, []);
    const asked = () => calls.filter(({ request }) => request === `GET /events/${ID}`).length;
    handlers[`GET /events/${ID}`] = ok({ ...DETAIL, status: "delivered" });
    handlers[ATTEMPTS] = page([{ ...FAILED, status: "succeeded", http_status_code: 200 }]);

    await vi.advanceTimersByTimeAsync(5_000);
    expect(await screen.findByText("Delivered")).toBeVisible();
    expect(await screen.findByText("Attempt 1: Delivered")).toBeVisible();
    const done = asked();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(asked()).toBe(done);
  } finally {
    vi.useRealTimers();
  }
});

test.each([
  [0, "0 ms"],
  [999, "999 ms"],
  [59_999, "59 s"],
  [60_000, "1 min"],
  [3_600_000, "1 h"],
  [5_430_000, "1 h 30 min"],
])("%d ms is %s", (ms, text) => expect(duration(ms)).toBe(text));

test("an unknown error code is shown as it is", () => {
  expect(errorText("new_kind")).toBe("new_kind");
  expect(errorText("constructor")).toBe("constructor");
});
