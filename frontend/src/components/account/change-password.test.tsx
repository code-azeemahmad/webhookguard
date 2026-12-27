import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { Providers } from "@/components/providers";
import { fakeApi, ok, refused } from "@/test/server";

import { ChangePassword } from "./change-password";

afterEach(() => vi.unstubAllGlobals());

const CHANGE = "POST /auth/password";
const NEW = "another long password";

async function change(current: string, next: string) {
  render(<ChangePassword email="ada@example.com" />, { wrapper: Providers });
  await userEvent.type(screen.getByLabelText("Current password"), current);
  await userEvent.type(screen.getByLabelText("New password"), next);
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
}

test("changes the password and forgets what was typed", async () => {
  const api = fakeApi({ [CHANGE]: ok(null) });
  await change("the old one", NEW);
  expect(await screen.findByText("Your password was changed.")).toBeVisible();
  expect(api.calls.find(({ request }) => request === CHANGE)?.body).toEqual({
    current_password: "the old one",
    new_password: NEW,
  });
  expect(screen.getByLabelText("Current password")).toHaveValue("");
  expect(screen.getByLabelText("New password")).toHaveValue("");
});

test("says at the field that the current password is wrong", async () => {
  fakeApi({ [CHANGE]: refused(403, "WRONG_PASSWORD", "The current password is wrong.") });
  await change("a guess", NEW);
  const field = screen.getByLabelText("Current password");
  await waitFor(() => expect(field).toHaveAccessibleDescription("The current password is wrong."));
  expect(field).toHaveFocus();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByText("Your password was changed.")).not.toBeInTheDocument();
});

test("shows other refusals above the form", async () => {
  fakeApi({ [CHANGE]: refused(429, "RATE_LIMITED", "Too many requests; retry later.") });
  await change("a guess", NEW);
  expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests");
});

test("refuses a short new password without asking the API", async () => {
  const api = fakeApi({});
  await change("the old one", "short");
  await waitFor(() => expect(screen.getByLabelText("New password")).toBeInvalid());
  expect(api.calls.some(({ request }) => request === CHANGE)).toBe(false);
});
