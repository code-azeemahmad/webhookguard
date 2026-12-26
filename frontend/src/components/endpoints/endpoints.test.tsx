import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "@/components/providers";
import type { Endpoint } from "@/lib/endpoints";
import { fakeApi, ok, refused } from "@/test/server";

import { EndpointDetail } from "./endpoint-detail";
import { EndpointList } from "./endpoint-list";
import { NewEndpoint } from "./new-endpoint";

const router = { replace: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));
afterEach(() => {
  vi.unstubAllGlobals();
  router.replace.mockReset();
});

const NO_SECRET = { enabled: false, secret_created_at: null, old_secret_expires_at: null };
const ENDPOINT: Endpoint = {
  id: "e1",
  name: "Orders",
  destination_url: "https://shop.example/hooks?key=hidden-part",
  capture_token_prefix: "wgc_abcd",
  max_attempts: 5,
  timeout_seconds: 10,
  dedupe_strategy: "none",
  dedupe_header: null,
  status: "active",
  paused_at: null,
  created_at: "2026-12-26T10:00:00Z",
  updated_at: "2026-12-26T10:00:00Z",
  signing: NO_SECRET,
  verification: { ...NO_SECRET, provider: null, last_rejected_at: null, last_rejection_reason: null },
};
const SIGNED = { enabled: true, secret_created_at: ENDPOINT.created_at, old_secret_expires_at: null };
const URL_SHOWN_ONCE = "https://wg.example/webhooks/in/wgc_secret-token";
const ISSUED = { ...ENDPOINT, capture_token: "wgc_secret-token", capture_url: URL_SHOWN_ONCE };

function show(page: React.ReactElement) {
  const client = createQueryClient();
  render(<QueryClientProvider client={client}>{page}</QueryClientProvider>);
  const cached = () =>
    JSON.stringify([
      client.getQueryCache().getAll().map((query) => query.state),
      client.getMutationCache().getAll().map((mutation) => mutation.state),
    ]);
  return { cached };
}
const click = (name: string) => userEvent.click(screen.getByRole("button", { name }));
const confirm = (name: string) =>
  userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name }));

async function showDetail(endpoint: Endpoint, handlers: Parameters<typeof fakeApi>[0] = {}) {
  const api = fakeApi({ "GET /endpoints/e1": ok(endpoint), ...handlers });
  const page = show(<EndpointDetail id="e1" />);
  await screen.findByRole("heading", { name: endpoint.name });
  return { ...api, ...page };
}

test("lists endpoints with their state, and only the host of a destination", async () => {
  fakeApi({ "GET /endpoints": ok([ENDPOINT, { ...ENDPOINT, id: "e2", status: "paused" }]) });
  show(<EndpointList />);

  const [first] = await screen.findAllByRole("link", { name: "Orders" });
  expect(first).toHaveAttribute("href", "/endpoints/e1");
  expect(screen.getByText("Active")).toBeVisible();
  expect(screen.getByText("Paused")).toBeVisible();
  expect(screen.getAllByText("shop.example")).toHaveLength(2);
  expect(document.body).not.toHaveTextContent("hidden-part");
});

test("says what to do when there are no endpoints", async () => {
  fakeApi({ "GET /endpoints": ok([]) });
  show(<EndpointList />);

  expect(await screen.findByText("You have no endpoints yet.")).toBeVisible();
});

test("a failed list is not shown as an empty one", async () => {
  fakeApi({ "GET /endpoints": refused(429, "RATE_LIMITED", "Too many requests.") });
  show(<EndpointList />);

  expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests.");
  expect(screen.queryByText("You have no endpoints yet.")).not.toBeInTheDocument();
});

test("creates an endpoint and shows its address once", async () => {
  const api = fakeApi({ "POST /endpoints": ok(ISSUED) });
  const { cached } = show(<NewEndpoint />);

  await userEvent.type(screen.getByLabelText("Name"), " Orders ");
  await userEvent.type(screen.getByLabelText("Destination address"), "https://shop.example/hooks");
  await userEvent.type(screen.getByLabelText("Attempts"), "3");
  await click("Create endpoint");

  expect(await screen.findByText(URL_SHOWN_ONCE)).toBeVisible();
  // The timeout was left empty: the API uses its default.
  expect(api.calls[0].body).toEqual({
    name: "Orders",
    destination_url: "https://shop.example/hooks",
    max_attempts: 3,
    dedupe_strategy: "none",
  });

  await click("I have saved it");
  expect(router.replace).toHaveBeenCalledWith("/endpoints/e1");
  await waitFor(() => expect(cached()).toContain("Orders"));
  const queries = JSON.stringify(JSON.parse(cached())[0]);
  expect(queries).not.toContain("wgc_secret-token");
});

test("explains mistakes at the fields without asking the API", async () => {
  const api = fakeApi({});
  show(<NewEndpoint />);

  await userEvent.type(screen.getByLabelText("Destination address"), "http://shop.example");
  await userEvent.type(screen.getByLabelText("Attempts"), "21");
  await userEvent.selectOptions(screen.getByLabelText("Repeated requests"), "header");
  await click("Create endpoint");

  await waitFor(() => expect(screen.getByLabelText("Name")).toBeInvalid());
  expect(screen.getByLabelText("Destination address")).toHaveAccessibleDescription(/https:\/\/\.$/);
  expect(screen.getByLabelText("Attempts")).toHaveAccessibleDescription(/from 1 to 20\.$/);
  expect(screen.getByLabelText("Header name")).toBeInvalid();
  expect(api.calls).toEqual([]);
});

test("shows the API's objection at its field, or else in general", async () => {
  const objection = (loc: string[], msg: string) =>
    refused(422, "VALIDATION_ERROR", "Request validation failed.", [{ loc, msg }]);
  const api = fakeApi({
    "POST /endpoints": objection(
      ["body", "destination_url"],
      "Value error, destination port must be 443 or 8443",
    ),
  });
  show(<NewEndpoint />);
  await userEvent.type(screen.getByLabelText("Name"), "Orders");
  await userEvent.type(screen.getByLabelText("Destination address"), "https://shop.example:1");
  await click("Create endpoint");

  await waitFor(() =>
    expect(screen.getByLabelText("Destination address")).toHaveAccessibleDescription(
      /Destination port must be 443 or 8443/,
    ),
  );
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();

  api.handlers["POST /endpoints"] = objection(["body"], "Value error, not like this");
  await userEvent.type(screen.getByLabelText("Destination address"), "2");
  await click("Create endpoint");
  expect(await screen.findByRole("alert")).toHaveTextContent("Not like this");
});

test("saves only what was changed", async () => {
  const { calls } = await showDetail(ENDPOINT, {
    "PATCH /endpoints/e1": ok({ ...ENDPOINT, max_attempts: 7 }),
  });
  expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();

  await userEvent.clear(screen.getByLabelText("Attempts"));
  await userEvent.type(screen.getByLabelText("Attempts"), "7");
  await click("Save changes");

  expect(await screen.findByText("Saved.")).toBeVisible();
  expect(calls.at(-1)).toEqual({ request: "PATCH /endpoints/e1", body: { max_attempts: 7 } });
});

test("sends both dedupe settings together", async () => {
  const saved = { dedupe_strategy: "header", dedupe_header: "x-id" } as const;
  const { calls } = await showDetail(ENDPOINT, {
    "PATCH /endpoints/e1": ok({ ...ENDPOINT, ...saved }),
  });

  await userEvent.selectOptions(screen.getByLabelText("Repeated requests"), "header");
  await userEvent.type(screen.getByLabelText("Header name"), "x-id");
  await click("Save changes");

  await screen.findByText("Saved.");
  expect(calls.at(-1)?.body).toEqual(saved);
});

test("asks before pausing, not before resuming", async () => {
  const paused = { ...ENDPOINT, status: "paused", paused_at: ENDPOINT.created_at } as const;
  const { calls } = await showDetail(ENDPOINT, {
    "POST /endpoints/e1/pause": ok(paused),
    "POST /endpoints/e1/resume": ok(ENDPOINT),
  });

  await click("Pause");
  expect(calls).toHaveLength(1);
  await confirm("Pause endpoint");
  expect(await screen.findByText("Paused")).toBeVisible();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  await click("Resume");
  expect(await screen.findByText("Active")).toBeVisible();
});

test("cancelling a question does nothing", async () => {
  const { calls } = await showDetail(ENDPOINT);

  await click("Delete endpoint");
  await confirm("Cancel");

  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(calls).toHaveLength(1);
});

test("deletes after a question and goes back to the list", async () => {
  await showDetail(ENDPOINT, { "DELETE /endpoints/e1": ok(null) });

  await click("Delete endpoint");
  await confirm("Delete endpoint");

  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/endpoints"));
});

test("keeps the question open and says why when it fails", async () => {
  await showDetail(ENDPOINT, { "DELETE /endpoints/e1": refused(429, "RATE_LIMITED", "Too many.") });

  await click("Delete endpoint");
  await confirm("Delete endpoint");

  expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("Too many.");
  expect(router.replace).not.toHaveBeenCalled();
});

test("replaces the capture address and forgets it once it is saved", async () => {
  const { cached } = await showDetail(ENDPOINT, { "POST /endpoints/e1/rotate-token": ok(ISSUED) });

  await click("Replace capture address");
  await confirm("Replace address");
  expect(await screen.findByText(URL_SHOWN_ONCE)).toBeVisible();

  await click("I have saved it");
  expect(screen.queryByText(URL_SHOWN_ONCE)).not.toBeInTheDocument();
  await waitFor(() => expect(cached()).not.toContain("wgc_secret-token"));
});

test("creates a signing secret and forgets it once it is saved", async () => {
  const { calls, handlers, cached } = await showDetail(ENDPOINT, {
    "POST /endpoints/e1/signing-secret": ok({ signing_secret: "whsec_new", signing: SIGNED }),
  });
  handlers["GET /endpoints/e1"] = ok({ ...ENDPOINT, signing: SIGNED });

  await click("Create signing secret");
  expect(await screen.findByText("whsec_new")).toBeVisible();
  expect(calls[1].body).toEqual({ expire_old_now: false });
  expect(await screen.findByRole("button", { name: "Stop signing" })).toBeVisible();

  await click("I have saved it");
  expect(screen.queryByText("whsec_new")).not.toBeInTheDocument();
  await waitFor(() => expect(cached()).not.toContain("whsec_new"));
});

test("a leaked signing secret can be ended at once", async () => {
  const { calls } = await showDetail(
    { ...ENDPOINT, signing: SIGNED },
    { "POST /endpoints/e1/signing-secret": ok({ signing_secret: "whsec_2", signing: SIGNED }) },
  );

  await click("Replace signing secret");
  await userEvent.click(screen.getByRole("checkbox"));
  await confirm("Replace secret");

  await screen.findByText("whsec_2");
  expect(calls[1].body).toEqual({ expire_old_now: true });
});

test("checks a provider's signatures with the secret entered, and forgets it", async () => {
  const { calls, cached } = await showDetail(ENDPOINT, {
    "PUT /endpoints/e1/signature-verification": ok({ ...ENDPOINT.verification, enabled: true }),
  });

  await click("Check signatures");
  await userEvent.selectOptions(screen.getByLabelText("Provider"), "github");
  await userEvent.type(screen.getByLabelText("Webhook secret"), "a-provider-secret");
  await click("Save secret");

  await waitFor(() => expect(screen.queryByLabelText("Webhook secret")).not.toBeInTheDocument());
  expect(calls[1].body).toEqual({
    provider: "github",
    secret: "a-provider-secret",
    expire_old_now: false,
  });
  await waitFor(() => expect(cached()).not.toContain("a-provider-secret"));
});

test("shows the last refused request of a checked endpoint", async () => {
  await showDetail({
    ...ENDPOINT,
    verification: {
      ...SIGNED,
      provider: "stripe",
      last_rejected_at: "2026-12-26T11:00:00Z",
      last_rejection_reason: "invalid",
    },
  });

  expect(screen.getByText("Only requests signed by Stripe are accepted.")).toBeVisible();
  expect(screen.getByText(/the signature was wrong/)).toBeVisible();
});

test("says that an endpoint does not exist", async () => {
  fakeApi({
    "GET /endpoints/e1": refused(404, "ENDPOINT_NOT_FOUND", "The requested endpoint does not exist."),
  });
  show(<EndpointDetail id="e1" />);

  expect(await screen.findByRole("alert")).toHaveTextContent("does not exist");
});
