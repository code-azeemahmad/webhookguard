// What a customer does in the dashboard, from the account to signing out, in a real browser
// against the real stack (T066, docs/testing.md). Started by scripts/journey.sh, which passes
// the address as JOURNEY_URL, and compares what the destination got with the hash that this
// writes to the file JOURNEY_SENT. The destination is a stand-in that answers every request with 200.
import assert from "node:assert/strict";
import { createHash, createHmac, randomUUID } from "node:crypto";
import { writeFileSync } from "node:fs";

import { chromium } from "playwright-core";

const BASE = process.env.JOURNEY_URL;
const EMAIL = `${randomUUID()}@journey.example.com`;
const PASSWORD = randomUUID();
const HIDDEN = "value-nobody-may-see";
const DELIVERY_MS = 60_000;

const browser = await chromium.launch({ channel: "chrome" });
const page = await (await browser.newContext()).newPage();
page.setDefaultTimeout(15_000);

// A browser reports a script or style that the content security policy blocks as an error, too.
const problems = [];
page.on("pageerror", (error) => problems.push(error.message));
page.on("console", (message) => {
  const expected = message.text().startsWith("Failed to load resource");
  if (message.type() === "error" && !expected) problems.push(message.text());
});

// Only this may fail: it is how the dashboard learns that nobody is signed in.
const isNobody = (status, path) => status === 401 && path === "/api/v1/auth/me";
page.on("response", (response) => {
  const { pathname } = new URL(response.url());
  if (response.status() >= 400 && !isNobody(response.status(), pathname)) {
    problems.push(`${response.status()} ${pathname}`);
  }
});

const button = (name, within = page) => within.getByRole("button", { name, exact: true });
const field = (label) => page.getByLabel(label, { exact: true });
const heading = (name) => page.getByRole("heading", { level: 1, name }).waitFor();
const open = (path) => page.goto(`${BASE}${path}`);
const confirm = (name) => button(name, page.getByRole("dialog")).click();

async function step(name, run) {
  await run();
  console.log(`ok  ${name}`);
}

async function shownOnce() {
  const value = await page.locator("code").first().innerText();
  await button("I have saved it").click();
  return value;
}

async function send(address, body, headers = {}) {
  const answer = await fetch(address, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body,
  });
  return { status: answer.status, body: await answer.json() };
}

const started = new Date().toISOString().slice(0, 10);
let capture;
let endpointPage;

async function journey() {
  await step("create an account", async () => {
    // By way of the sign-in page: that it appears shows that the page's scripts run. A form that
    // is filled before would lose its values.
    await open("/endpoints");
    await page.waitForURL("**/login*");
    await page.getByRole("link", { name: "Create an account" }).click();
    await heading("Create an account");
    await field("Email").fill(EMAIL);
    await field("Password").fill(PASSWORD);
    await button("Create account").click();
    await page.waitForURL("**/endpoints");
  });

  await step("create an endpoint and get its address", async () => {
    await open("/endpoints/new");
    await field("Name").fill("Orders");
    await field("Destination address").fill("https://r0.example.com/hook");
    await field("Fields to hide").fill("tax_id");
    await button("Create endpoint").click();
    capture = await shownOnce();
    assert.match(capture, /\/webhooks\/in\/wgc_/);
    await heading("Orders");
    endpointPage = new URL(page.url()).pathname;
  });

  let event;
  await step("see a webhook delivered, without its secrets", async () => {
    const original = JSON.stringify({ order: 7, password: HIDDEN, taxId: HIDDEN });
    writeFileSync(process.env.JOURNEY_SENT, createHash("sha256").update(original).digest("hex"));
    const sent = await send(`${capture}?token=${HIDDEN}`, original);
    assert.equal(sent.status, 202);
    event = sent.body.data.event_id;
    await open("/events");
    await page.getByRole("link", { name: event }).click();
    await page.getByRole("status").getByText("Delivered", { exact: true }).waitFor({ timeout: DELIVERY_MS });
    await page.getByText("The destination answered 200").waitFor();
    const body = page.getByRole("region", { name: "Body" });
    assert.match(await body.innerText(), /"order":7/);
    assert.ok(!(await page.content()).includes(HIDDEN), "a secret is shown");
  });

  await step("replay it", async () => {
    await button("Replay").click();
    await confirm("Replay event");
    await page
      .getByText("The destination answered 200")
      .nth(1)
      .waitFor({ timeout: DELIVERY_MS });
  });

  await step("pause and resume", async () => {
    await open(endpointPage);
    await button("Pause").click();
    await confirm("Pause endpoint");
    await button("Resume").waitFor();
    assert.equal((await send(capture, "{}")).status, 503);
    await button("Resume").click();
    await button("Pause").waitFor();
    assert.equal((await send(capture, "{}")).status, 202);
  });

  await step("accept only signed webhooks", async () => {
    const secret = randomUUID();
    await button("Check signatures").click();
    await field("Provider").selectOption("github");
    await field("Webhook secret").fill(secret);
    await button("Save secret").click();
    await page.getByText("Only requests signed by GitHub are accepted.").waitFor();
    assert.equal((await send(capture, "{}")).status, 401);
    const signature = `sha256=${createHmac("sha256", secret).update("{}").digest("hex")}`;
    const signed = await send(capture, "{}", { "X-Hub-Signature-256": signature });
    assert.equal(signed.status, 202);
  });

  await step("create an API key and use it", async () => {
    await open("/api-keys");
    await field("Name").fill("Journey");
    await button("Create key").click();
    const key = await shownOnce();
    const answer = await fetch(`${BASE}/api/v1/events`, {
      headers: { Authorization: `Bearer ${key}` },
    });
    assert.equal(answer.status, 200);
    assert.equal((await answer.json()).data.length, 3);
    await page.getByRole("button", { name: "Revoke Journey" }).waitFor();
  });

  await step("see what is used today", async () => {
    await open("/overview");
    // Fewer if it has just been midnight UTC.
    const sameDay = new Date().toISOString().slice(0, 10) === started;
    await page.getByText(sameDay ? "3 of 10,000" : /^[0-3] of 10,000$/).waitFor();
  });

  await step("delete the endpoint", async () => {
    await open(endpointPage);
    await button("Delete endpoint").click();
    await confirm("Delete endpoint");
    await page.waitForURL("**/endpoints");
    assert.equal((await send(capture, "{}")).status, 404);
  });

  await step("sign out and in again", async () => {
    await button("Sign out").click();
    await page.waitForURL("**/login*");
    await open("/events");
    await page.waitForURL("**/login*");
    await field("Email").fill(EMAIL);
    await field("Password").fill(PASSWORD);
    await button("Sign in").click();
    await page.getByRole("link", { name: event }).waitFor();
  });

  assert.deepEqual(problems, [], "the browser reported errors");
}

try {
  await journey();
} catch (error) {
  // Without the address' query and without the page's content, which can hold a secret.
  console.error(`FAIL at ${new URL(page.url()).pathname}`, problems);
  throw error;
} finally {
  await browser.close();
}
