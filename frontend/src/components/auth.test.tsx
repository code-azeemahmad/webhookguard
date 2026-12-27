import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { Account } from "@/components/account/account";
import { AppShell } from "@/components/app-shell";
import { createQueryClient, Providers } from "@/components/providers";
import { Register } from "@/components/register";
import { SignIn } from "@/components/sign-in";
import { request } from "@/lib/api";
import { fakeApi, ok, refused } from "@/test/server";

const router = { replace: vi.fn() };
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/endpoints",
}));

const USER = { id: "u1", email: "ada@example.com", created_at: "2026-12-26T10:00:00Z" };
const PASSWORD = "correct horse battery";

beforeEach(() => window.history.replaceState(null, "", "/endpoints?x=1"));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  router.replace.mockReset();
});

async function fill(email: string, password: string, button: string) {
  await userEvent.type(screen.getByLabelText("Email"), email);
  await userEvent.type(screen.getByLabelText("Password"), password);
  await userEvent.click(screen.getByRole("button", { name: button }));
}

test("signs in and goes where the person was heading", async () => {
  const api = fakeApi({ "POST /auth/login": ok(USER) });
  render(<SignIn next="/events" />, { wrapper: Providers });

  await fill("ada@example.com", PASSWORD, "Sign in");

  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/events"));
  expect(api.calls).toEqual([
    {
      request: "POST /auth/login",
      body: { email: "ada@example.com", password: PASSWORD, end_other_sessions: false },
    },
  ]);
});

test("can sign out everywhere else while signing in", async () => {
  const api = fakeApi({ "POST /auth/login": ok(USER) });
  render(<SignIn next="/events" />, { wrapper: Providers });
  await userEvent.click(screen.getByRole("checkbox", { name: "Sign out everywhere else" }));
  await fill("ada@example.com", PASSWORD, "Sign in");
  await waitFor(() => expect(api.calls).toHaveLength(1));
  expect(api.calls[0]!.body).toMatchObject({ end_other_sessions: true });
});

test("asks to sign in again when an action finds that the session has ended", async () => {
  fakeApi({
    "GET /auth/me": ok(USER),
    "GET /auth/sessions": ok([
      { created_at: USER.created_at, last_seen_at: USER.created_at, current: true },
      { created_at: USER.created_at, last_seen_at: USER.created_at, current: false },
    ]),
    "POST /auth/sessions/end-others": refused(401, "NOT_AUTHENTICATED"),
  });
  render(
    <AppShell>
      <Account />
    </AppShell>,
    { wrapper: Providers },
  );
  const name = "Sign out everywhere else";
  await userEvent.click(await screen.findByRole("button", { name }));
  await userEvent.click(screen.getAllByRole("button", { name }).at(-1)!);
  await waitFor(() => expect(router.replace).toHaveBeenCalled());
  expect(screen.queryByText("Where you are signed in")).not.toBeInTheDocument();
});

test("shows why signing in failed and stays", async () => {
  fakeApi({
    "POST /auth/login": refused(401, "INVALID_CREDENTIALS", "Invalid email or password."),
  });
  render(<SignIn next="/events" />, { wrapper: Providers });

  await fill("ada@example.com", "wrong", "Sign in");

  expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
  expect(router.replace).not.toHaveBeenCalled();
});

test("names the fields to correct without asking the API", async () => {
  const api = fakeApi({});
  render(<Register />, { wrapper: Providers });

  await fill("ada", "short", "Create account");

  expect(await screen.findByLabelText("Email")).toBeInvalid();
  expect(screen.getByLabelText("Password")).toHaveAccessibleDescription(
    /Use at least 12 characters/,
  );
  expect(api.calls).toEqual([]);
});

test("creates the account, then signs in", async () => {
  const api = fakeApi({ "POST /auth/register": ok(USER), "POST /auth/login": ok(USER) });
  render(<Register />, { wrapper: Providers });

  await fill("ada@example.com", PASSWORD, "Create account");

  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/endpoints"));
  expect(api.calls.map((call) => call.request)).toEqual([
    "POST /auth/register",
    "POST /auth/login",
  ]);
});

test("shows nothing private without a session and asks to sign in", async () => {
  fakeApi({ "GET /auth/me": refused(401, "NOT_AUTHENTICATED") });
  render(<AppShell>private</AppShell>, { wrapper: Providers });

  await waitFor(() =>
    expect(router.replace).toHaveBeenCalledWith("/login?next=%2Fendpoints%3Fx%3D1"),
  );
  expect(screen.queryByText("private")).not.toBeInTheDocument();
});

test("does not take an outage for a missing session", async () => {
  fakeApi({ "GET /auth/me": refused(429, "RATE_LIMITED", "Too many requests.") });
  render(<AppShell>private</AppShell>, { wrapper: Providers });

  expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests.");
  expect(router.replace).not.toHaveBeenCalled();
});

test("signs out", async () => {
  fakeApi({ "GET /auth/me": ok(USER), "POST /auth/logout": ok(null) });
  render(<AppShell>private</AppShell>, { wrapper: Providers });
  expect(await screen.findByText("private")).toBeVisible();
  expect(screen.getByRole("link", { name: "Endpoints" })).toHaveAttribute("aria-current", "page");

  await userEvent.click(screen.getByRole("button", { name: "Sign out" }));

  // Not to the page of the one who left: the next person may be someone else.
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
  expect(router.replace).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("private")).not.toBeInTheDocument();
});

/** A page whose data belongs to the signed-in account. */
function Notes() {
  const notes = useQuery({
    queryKey: ["notes"],
    queryFn: () => request<string>("GET", "/notes"),
    staleTime: Infinity,
  });
  return <p>{notes.data ?? "no notes"}</p>;
}

test("another account in the same browser sees nothing of the first", async () => {
  const api = fakeApi({ "GET /auth/me": ok(USER), "GET /notes": ok("of Ada") });
  render(
    <AppShell>
      <Notes />
    </AppShell>,
    { wrapper: Providers },
  );
  expect(await screen.findByText("of Ada")).toBeVisible();

  // Someone signs in as Bob in another tab, then comes back to this one.
  api.handlers["GET /auth/me"] = ok({ ...USER, id: "u2", email: "bob@example.com" });
  api.handlers["GET /notes"] = refused(429, "RATE_LIMITED");
  await act(async () => {
    vi.setSystemTime(Date.now() + 60_000);
    window.dispatchEvent(new Event("visibilitychange"));
  });

  expect(await screen.findByText("bob@example.com")).toBeVisible();
  expect(screen.queryByText("of Ada")).not.toBeInTheDocument();
});

test("signing in forgets what an earlier account saw", async () => {
  fakeApi({
    "POST /auth/login": ok({ ...USER, id: "u2" }),
  });
  const client = createQueryClient();
  client.setQueryData(["notes"], "of Ada");
  render(<SignIn next="/endpoints" />, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });

  await fill("bob@example.com", PASSWORD, "Sign in");

  await waitFor(() => expect(router.replace).toHaveBeenCalled());
  expect(client.getQueryData(["notes"])).toBeUndefined();
});

test("shows what the API found wrong at the field", async () => {
  fakeApi({
    "POST /auth/register": refused(422, "VALIDATION_ERROR", "Request validation failed.", [
      { loc: ["body", "email"], msg: "value is not a valid email address", type: "value_error" },
    ]),
  });
  render(<Register />, { wrapper: Providers });

  await fill("ada@corp.local", PASSWORD, "Create account");

  await waitFor(() => expect(screen.getByLabelText("Email")).toBeInvalid());
  expect(screen.getByLabelText("Email")).toHaveAccessibleDescription(
    "Value is not a valid email address",
  );
});

test("sends a new account to the sign-in if signing in fails", async () => {
  fakeApi({ "POST /auth/register": ok(USER), "POST /auth/login": refused(429, "RATE_LIMITED") });
  render(<Register />, { wrapper: Providers });

  await fill("ada@example.com", PASSWORD, "Create account");

  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login?created=1"));
});

test("counts the characters of a password as the API does", async () => {
  const api = fakeApi({});
  render(<Register />, { wrapper: Providers });

  await userEvent.type(screen.getByLabelText("Email"), "ada@example.com");
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "🔑".repeat(6) } });
  await userEvent.click(screen.getByRole("button", { name: "Create account" }));

  expect(await screen.findByLabelText("Password")).toBeInvalid();
  expect(api.calls).toEqual([]);
});
