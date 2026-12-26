import type { Attempt, EventStatus } from "@/lib/events";

export const STATUS_NAMES: Record<EventStatus, string> = {
  pending: "Pending",
  processing: "Being delivered",
  retry_scheduled: "Retry scheduled",
  delivered: "Delivered",
  dead: "Failed",
  cancelled: "Cancelled",
};

const ERRORS: Record<string, string> = {
  blocked: "The destination is not a public address, so nothing was sent",
  timeout: "The destination did not answer in time",
  connection: "No connection to the destination",
  tls: "The destination's certificate or encryption was not accepted",
  protocol: "The destination's answer was not valid HTTP",
  worker_lost: "WebhookGuard was interrupted. The destination may have received the request",
  loop_detected: "The event came from WebhookGuard itself, so it was not sent on",
  proxy_unavailable: "WebhookGuard could not send. This attempt does not count",
  signing_unavailable: "WebhookGuard could not sign the request. This attempt does not count",
};
const HTTP_ERROR = /^http_(\d+)$/;

/** Says what an error code of the API means. An unknown one is shown as it is. */
export function errorText(code: string): string {
  const status = HTTP_ERROR.exec(code)?.[1];
  if (status) return `The destination answered ${status}`;
  return Object.hasOwn(ERRORS, code) ? ERRORS[code] : code;
}

export function attemptText(attempt: Attempt): string {
  if (attempt.status === "started") return "Waiting for the destination's answer";
  if (attempt.http_status_code !== null) {
    return `The destination answered ${attempt.http_status_code}`;
  }
  return attempt.error_type ? errorText(attempt.error_type) : "No details";
}

const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;

/** A length of time in its largest one or two units: "840 ms", "12 s", "3 min 5 s", "2 h". */
export function duration(ms: number): string {
  if (ms < SECOND) return `${Math.max(0, Math.round(ms))} ms`;
  const parts = (big: number, bigName: string, small: number, smallName: string) => {
    const rest = Math.floor((ms % big) / small);
    return `${Math.floor(ms / big)} ${bigName}${rest ? ` ${rest} ${smallName}` : ""}`;
  };
  if (ms < MINUTE) return `${Math.floor(ms / SECOND)} s`;
  return ms < HOUR ? parts(MINUTE, "min", SECOND, "s") : parts(HOUR, "h", MINUTE, "min");
}
