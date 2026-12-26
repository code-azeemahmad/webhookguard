/**
 * The only way this app talks to the backend (docs/api.md).
 *
 * Requests go to the same origin. The session is an HttpOnly cookie, so no code here can read it
 * or needs to store a credential.
 */

export type ErrorDetail = { loc?: (string | number)[]; msg?: string };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId: string | null = null,
    readonly details: ErrorDetail[] = [],
    readonly retryAfterSeconds: number | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export type Page<T> = { items: T[]; nextCursor: string | null };

type Envelope = {
  success?: boolean;
  data?: unknown;
  pagination?: { next_cursor: string | null };
  error?: { code?: string; message?: string; details?: ErrorDetail[] };
};

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

const UNREACHABLE = "WebhookGuard cannot be reached. Check your connection and try again.";
const UNEXPECTED = "WebhookGuard gave an unexpected answer. Try again in a moment.";

async function send(method: Method, path: string, body?: unknown): Promise<Envelope> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method,
      credentials: "same-origin",
      cache: "no-store",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "UNREACHABLE", UNREACHABLE);
  }

  // Nginx answers some errors itself, and not always with JSON.
  const envelope = (await response.json().catch(() => null)) as Envelope | null;
  if (response.ok && envelope?.success === true) return envelope;

  const retryAfter = Number(response.headers.get("Retry-After"));
  throw new ApiError(
    response.status,
    envelope?.error?.code ?? "UNEXPECTED",
    envelope?.error?.message ?? UNEXPECTED,
    response.headers.get("X-Request-ID"),
    envelope?.error?.details ?? [],
    retryAfter > 0 ? retryAfter : null,
  );
}

export async function request<T>(method: Method, path: string, body?: unknown): Promise<T> {
  return (await send(method, path, body)).data as T;
}

export async function requestPage<T>(path: string): Promise<Page<T>> {
  const envelope = await send("GET", path);
  return { items: envelope.data as T[], nextCursor: envelope.pagination?.next_cursor ?? null };
}

/** What to tell the person. The API's own messages are written for them. */
export function errorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return UNEXPECTED;
  if (error.code === "RATE_LIMITED" && error.retryAfterSeconds !== null) {
    return `Too many requests. Try again in ${error.retryAfterSeconds} seconds.`;
  }
  return error.message;
}

export function isNotAuthenticated(error: unknown): boolean {
  return error instanceof ApiError && error.code === "NOT_AUTHENTICATED";
}
