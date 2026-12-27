const HOME = "/overview";
/** The dashboard's sections. A new one has to be added here. */
const PAGE = /^\/(account|overview|analytics|endpoints|events|api-keys)([/?]|$)/;

/** Where to go after signing in. Only a page of the dashboard: `next` comes from the address bar. */
export function safeNext(next: string | null): string {
  const base = "https://same-site.invalid";
  if (!next || !URL.canParse(next, base)) return HOME;
  const url = new URL(next, base);
  // Check what is returned, not what came in: "/.//evil.example" resolves to "//evil.example".
  const page = url.pathname + url.search;
  return url.origin === base && PAGE.test(page) ? page : HOME;
}
