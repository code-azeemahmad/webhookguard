import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { Providers } from "@/components/providers";
import { fakeApi, ok, refused } from "@/test/server";

import { Account } from "./account";

afterEach(() => vi.unstubAllGlobals());

const HERE = {
  created_at: "2026-12-27T10:00:00Z",
  last_seen_at: "2026-12-27T11:00:00Z",
  current: true,
};
const ELSEWHERE = { ...HERE, current: false };
const ME = { "GET /auth/me": ok({ id: "u", email: "ada@example.com", created_at: "" }) };
const END = "POST /auth/sessions/end-others";
const BUTTON = { name: "Sign out everywhere else" };

test("signs out all other sessions, after asking", async () => {
  const api = fakeApi({
    ...ME,
    "GET /auth/sessions": ok([HERE, ELSEWHERE, ELSEWHERE]),
    [END]: ok({ ended: 2 }),
  });
  render(<Account />, { wrapper: Providers });

  expect(await screen.findAllByRole("rowheader", { name: "Another browser" })).toHaveLength(2);
  await userEvent.click(screen.getByRole("button", BUTTON));
  expect(api.calls.some(({ request }) => request === END)).toBe(false);

  api.handlers["GET /auth/sessions"] = ok([HERE]);
  await userEvent.click(screen.getAllByRole("button", BUTTON).at(-1)!);
  const result = await screen.findByText("2 other sessions were signed out.");
  expect(result).toHaveFocus();
  await waitFor(() =>
    expect(screen.queryByRole("rowheader", { name: "Another browser" })).not.toBeInTheDocument(),
  );
  expect(screen.queryByRole("button", BUTTON)).not.toBeInTheDocument();
});

test("with this session only, there is nothing to sign out", async () => {
  fakeApi({ ...ME, "GET /auth/sessions": ok([HERE]) });
  render(<Account />, { wrapper: Providers });
  expect(await screen.findByRole("rowheader", { name: "This browser" })).toBeVisible();
  expect(await screen.findByText("Signed in as ada@example.com")).toBeVisible();
  expect(screen.queryByRole("button", BUTTON)).not.toBeInTheDocument();
});

test("a failure is shown in the dialog, nothing is claimed, and the list is read again", async () => {
  const api = fakeApi({
    ...ME,
    "GET /auth/sessions": ok([HERE, ELSEWHERE]),
    [END]: refused(500, "INTERNAL_ERROR", "Something went wrong."),
  });
  render(<Account />, { wrapper: Providers });
  await userEvent.click(await screen.findByRole("button", BUTTON));
  await userEvent.click(screen.getAllByRole("button", BUTTON).at(-1)!);
  expect(await screen.findByText("Something went wrong.")).toBeVisible();
  expect(screen.queryByText(/signed out\./)).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await userEvent.click(screen.getByRole("button", BUTTON));
  expect(screen.queryByText("Something went wrong.")).not.toBeInTheDocument();

  api.handlers["GET /auth/sessions"] = ok([HERE]); // they ended, but the answer is lost
  await userEvent.click(screen.getAllByRole("button", BUTTON).at(-1)!);
  await waitFor(() =>
    expect(screen.queryByRole("rowheader", { name: "Another browser" })).not.toBeInTheDocument(),
  );
});

test("says so when the list is cut", async () => {
  fakeApi({ ...ME, "GET /auth/sessions": ok([HERE, ...Array(99).fill(ELSEWHERE)]) });
  render(<Account />, { wrapper: Providers });
  expect(await screen.findByText(/Only the 100 most recently used/)).toBeVisible();
});
