"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Fragment, type ReactNode, useEffect } from "react";

import { ErrorAlert } from "@/components/ui/alert";
import { useSession, useSignOut } from "@/lib/session";

const SECTIONS = [
  { href: "/overview", label: "Overview" },
  { href: "/endpoints", label: "Endpoints" },
  { href: "/events", label: "Events" },
  { href: "/analytics", label: "Analytics" },
  { href: "/api-keys", label: "API keys" },
] as const;

/**
 * Everything behind the sign-in. This only decides what to show: the API checks every request
 * itself.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const session = useSession();
  const signOut = useSignOut();
  // While it is being asked for again, "nobody" may be out of date.
  const signedOut = session.data === null && !session.isFetching;
  const leaving = signOut.isPending || signOut.isSuccess;

  useEffect(() => {
    if (!signedOut) return;
    // After signing out, the next person may be someone else: do not lead them to this page.
    const here = window.location.pathname + window.location.search;
    router.replace(leaving ? "/login" : `/login?next=${encodeURIComponent(here)}`);
  }, [signedOut, leaving, router]);

  if (session.error && !session.data) {
    return (
      <main className="mx-auto max-w-lg px-4 py-16">
        <ErrorAlert error={session.error} onRetry={() => void session.refetch()} />
      </main>
    );
  }
  if (!session.data) {
    return (
      <p role="status" className="px-4 py-16 text-center text-muted">
        Loading…
      </p>
    );
  }

  return (
    <>
      <a href="#content" className="sr-only focus:not-sr-only focus:absolute focus:p-3">
        Skip to content
      </a>
      <header className="border-b border-line bg-paper">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
          <Link href="/overview" className="font-semibold">
            WebhookGuard
          </Link>
          <nav aria-label="Main" className="flex flex-wrap gap-1">
            {SECTIONS.map(({ href, label }) => (
              <Link
                key={href}
                href={href}
                aria-current={pathname.startsWith(href) ? "page" : undefined}
                className="rounded px-3 py-2 text-sm hover:bg-wash aria-[current=page]:bg-wash aria-[current=page]:font-semibold"
              >
                {label}
              </Link>
            ))}
          </nav>
          <div className="ml-auto flex min-w-0 items-center gap-3 text-sm">
            <Link
              href="/account"
              aria-label={`Account: ${session.data.email}`}
              aria-current={pathname.startsWith("/account") ? "page" : undefined}
              className="truncate rounded px-3 py-2 text-muted hover:bg-wash aria-[current=page]:bg-wash"
            >
              {session.data.email}
            </Link>
            <button
              type="button"
              disabled={signOut.isPending}
              onClick={() => signOut.mutate()}
              className="shrink-0 rounded px-3 py-2 font-medium hover:bg-wash"
            >
              Sign out
            </button>
          </div>
        </div>
      </header>
      <main id="content" className="mx-auto max-w-6xl px-4 py-8">
        {signOut.error && <ErrorAlert error={signOut.error} />}
        {/* A new account starts with new pages, so none can show what it held before. */}
        <Fragment key={session.data.id}>{children}</Fragment>
      </main>
    </>
  );
}
