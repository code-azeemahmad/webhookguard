// Sends webhooks (T062). TARGET: where to; and either
//   VUS + DURATION: that many senders, each sending the next as soon as the last is answered,
//   RATE + DURATION: that many per second, however long the answers take, or
//   COUNT: exactly that many.
// ONE=1: all of them to one customer.
import http from "k6/http";
import { Counter, Trend } from "k6/metrics";

const { TARGET, VUS, DURATION, RATE, COUNT, ONE } = __ENV;
const tokens = JSON.parse(open("/tokens.json")).slice(0, ONE ? 1 : undefined);
// About 2 KB, like a typical event of a payment provider.
const body = JSON.stringify({ id: "evt_load", type: "invoice.paid", data: "x".repeat(2000) });
const accepted = new Counter("accepted");
const limited = new Counter("limited");
const busy = new Counter("busy");
const failed = new Counter("failed");
// Only of accepted webhooks: a refusal says nothing about how long storing one takes.
const duration = new Trend("accepted_duration", true);

function scenario() {
  if (COUNT) {
    return { executor: "shared-iterations", vus: 10, iterations: Number(COUNT), maxDuration: "2m" };
  }
  if (RATE) {
    return {
      executor: "constant-arrival-rate",
      rate: Number(RATE),
      duration: DURATION,
      // Below the 50 connections Nginx allows one address: only the rate is to be limited.
      preAllocatedVUs: 40,
      maxVUs: 40,
    };
  }
  return { executor: "constant-vus", vus: Number(VUS), duration: DURATION, gracefulStop: "35s" };
}

export const options = {
  scenarios: { capture: scenario() },
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
};

export default function () {
  const token = tokens[(__VU + __ITER) % tokens.length];
  const answer = http.post(`${TARGET}/webhooks/in/${token}`, body, {
    headers: { "Content-Type": "application/json", Host: "localhost" },
    tags: { name: "capture" }, // the address holds a token
    timeout: "30s",
  });
  if (answer.status === 202) {
    accepted.add(1);
    duration.add(answer.timings.duration);
  } else if (answer.status === 429) limited.add(1);
  else if (answer.status === 503) busy.add(1);
  else {
    failed.add(1);
    // run.sh shows these if the test fails. Not the address, which holds a token.
    console.error(`status ${answer.status}, error code ${answer.error_code}`);
  }
}

export function handleSummary(data) {
  const m = data.metrics;
  const count = (name) => (m[name] ? m[name].values.count : 0);
  const time = m.accepted_duration ? m.accepted_duration.values : {};
  const result = {
    accepted: count("accepted"),
    limited: count("limited"),
    busy: count("busy"),
    failed: count("failed"),
    // Until the last answer, some seconds after the last request.
    accepted_per_second: Math.round((count("accepted") * 1000) / data.state.testRunDurationMs),
    median_ms: Math.round(time.med),
    p95_ms: Math.round(time["p(95)"]),
    p99_ms: Math.round(time["p(99)"]),
    max_ms: Math.round(time.max),
  };
  return { stdout: `${JSON.stringify(result)}\n` };
}
