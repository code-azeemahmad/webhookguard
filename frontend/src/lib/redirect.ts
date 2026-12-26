const HOME = "/endpoints";

/** Where to go after signing in. Only a path on this site: `next` comes from the address bar. */
export function safeNext(next: string | null): string {
  if (!next || !next.startsWith("/")) return HOME;
  try {
    const base = "https://same-site.invalid";
    const url = new URL(next, base);
    return url.origin === base ? url.pathname + url.search : HOME;
  } catch {
    return HOME;
  }
}
