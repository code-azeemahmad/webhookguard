import { type NextRequest, NextResponse } from "next/server";

import { API_ORIGIN } from "@/lib/api-origin";

/**
 * A strict content security policy, with a new nonce for every page (ADR-041). The dashboard
 * shows text that strangers sent: if it ever reached the page as markup, no script in it would
 * run.
 */
export function contentSecurityPolicy(
  nonce: string,
  development: boolean,
  apiOrigin = "",
): string {
  return [
    "default-src 'none'",
    // React needs eval in development, and only there.
    `script-src 'nonce-${nonce}' 'strict-dynamic'${development ? " 'unsafe-eval'" : ""}`,
    `style-src 'self' ${development ? "'unsafe-inline'" : `'nonce-${nonce}'`}`,
    "img-src 'self'",
    "font-src 'self'",
    // Next.js fetches the next page from the dashboard's own origin.
    `connect-src 'self'${apiOrigin && ` ${apiOrigin}`}`,
    // Scripts send every form. One sent before they have loaded would carry its password here.
    "form-action 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}

export function proxy(request: NextRequest): NextResponse {
  // Pages are only read.
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new NextResponse(null, { status: 405, headers: { Allow: "GET, HEAD" } });
  }

  const nonce = Buffer.from(crypto.getRandomValues(new Uint8Array(16))).toString("base64");
  const policy = contentSecurityPolicy(nonce, process.env.NODE_ENV === "development", API_ORIGIN);

  // Next.js reads the nonce from this request header and puts it on its own scripts.
  const headers = new Headers(request.headers);
  headers.set("Content-Security-Policy", policy);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", policy);
  // no-transform: Cloudflare must not add its own scripts, which the policy would block.
  response.headers.set("Cache-Control", "no-store, no-transform");
  return response;
}

export const config = { matcher: "/((?!_next/static/).*)" };
