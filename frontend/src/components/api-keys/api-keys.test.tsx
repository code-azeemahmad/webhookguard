import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "@/components/providers";
import type { ApiKey } from "@/lib/api-keys";
import { fakeApi, ok, refused } from "@/test/server";

import { ApiKeys } from "./api-keys";

afterEach(() => vi.unstubAllGlobals());

const KEY: ApiKey = {
  id: "k1",
  name: "Billing",
  key_prefix: "wgk_abcd",
  created_at: "2020-01-01T00:00:00Z",
  expires_at: "2020-02-01T00:00:00Z",
  last_used_at: null,
};

function show() {
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <ApiKeys />
    </QueryClientProvider>,
  );
  return client;
}

test("lists the keys and marks an expired one", async () => {
  fakeApi({ "GET /api-keys": ok([KEY, { ...KEY, id: "k2", name: "New", expires_at: null }]) });
  show();

  const expired = (await screen.findByRole("rowheader", { name: "Billing" })).closest("tr")!;
  expect(expired).toHaveTextContent("Expired:");
  const other = screen.getByRole("rowheader", { name: "New" }).closest("tr")!;
  expect(other).not.toHaveTextContent("Expired:");
});

test("creates a key, shows it once and forgets it", async () => {
  const api = fakeApi({
    "GET /api-keys": ok([]),
    "POST /api-keys": ok({ ...KEY, key: "wgk_whole-key" }),
  });
  const client = show();

  expect(screen.getByRole("button", { name: "Create key" })).toBeDisabled();
  await userEvent.type(screen.getByLabelText("Name"), " Billing ");
  await userEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText("wgk_whole-key")).toBeVisible();
  expect(api.calls.find(({ request }) => request === "POST /api-keys")?.body).toEqual({
    name: "Billing",
    expires_in_days: 90,
  });

  await userEvent.click(screen.getByRole("button", { name: "I have saved it" }));
  expect(screen.queryByText("wgk_whole-key")).not.toBeInTheDocument();
  await waitFor(() => {
    const kept = [
      ...client.getQueryCache().getAll().map((query) => query.state),
      ...client.getMutationCache().getAll().map((mutation) => mutation.state),
    ];
    expect(JSON.stringify(kept)).not.toContain("wgk_whole-key");
  });
});

test("a key without an end is asked for as such", async () => {
  const api = fakeApi({
    "GET /api-keys": ok([]),
    "POST /api-keys": refused(409, "API_KEY_LIMIT_REACHED", "Revoke a key first."),
  });
  show();

  await userEvent.type(screen.getByLabelText("Name"), "Billing");
  await userEvent.selectOptions(screen.getByLabelText("Expires after"), "never");
  await userEvent.click(screen.getByRole("button", { name: "Create key" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("Revoke a key first.");
  expect(api.calls.at(-1)?.body).toEqual({ name: "Billing", expires_in_days: null });
});

test("revokes the chosen key after a question", async () => {
  const api = fakeApi({
    "GET /api-keys": ok([KEY, { ...KEY, id: "k2", name: "New" }]),
    "DELETE /api-keys/k2": () => {
      api.handlers["GET /api-keys"] = ok([KEY]);
      return ok(null);
    },
  });
  show();

  await userEvent.click(await screen.findByRole("button", { name: "Revoke New" }));
  expect(api.calls).toHaveLength(1);
  await userEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", { name: "Revoke key" }),
  );

  await waitFor(() => expect(screen.queryByRole("button", { name: "Revoke New" })).toBeNull());
  expect(screen.getByRole("button", { name: "Revoke Billing" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "API keys" })).toHaveFocus();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});
