/**
 * Where the API is. Empty: on the dashboard's own origin, as in development, where Nginx serves
 * both. In production the API has a host of its own (ADR-059). Next.js puts the value into the
 * scripts while it builds, so changing it needs a new build.
 */
export function parseApiOrigin(value: string | undefined): string {
  if (!value) return "";
  // It becomes part of the content security policy: a bare origin and nothing else.
  if (!/^https:\/\/[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?$/.test(value)) {
    throw new Error("NEXT_PUBLIC_API_ORIGIN must be an https origin, like https://api.example.com");
  }
  return value;
}

export const API_ORIGIN = parseApiOrigin(process.env.NEXT_PUBLIC_API_ORIGIN);
