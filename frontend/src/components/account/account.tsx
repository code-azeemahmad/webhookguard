"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { flushSync } from "react-dom";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { Section } from "@/components/ui/section";
import { Time } from "@/components/ui/time";
import { useSession } from "@/lib/session";
import { MAX_LISTED, type OpenSession, useEndOtherSessions, useSessions } from "@/lib/sessions";

import { ChangePassword } from "./change-password";

export function Account() {
  const user = useSession().data;
  return (
    <>
      <h1 className="text-2xl font-semibold">Account</h1>
      <p className="mt-2 mb-6">Signed in as {user?.email}</p>
      <Sessions />
      {user && <ChangePassword email={user.email} />}
    </>
  );
}

function Sessions() {
  const sessions = useSessions();
  const end = useEndOtherSessions();
  const [asking, setAsking] = useState(false);
  const result = useRef<HTMLParagraphElement>(null);
  const others = sessions.data?.filter(({ current }) => !current) ?? [];
  const ended = end.data?.ended;
  return (
    <Section title="Where you are signed in">
      <ErrorAlert error={sessions.error} onRetry={() => void sessions.refetch()} />
      {sessions.isPending && <p role="status">Loading sessions…</p>}
      {sessions.data && <SessionTable sessions={sessions.data} />}
      {sessions.data && sessions.data.length >= MAX_LISTED && (
        <p className="text-sm text-muted">
          Only the {MAX_LISTED} most recently used sessions are listed.
        </p>
      )}
      <p ref={result} tabIndex={-1} role="status">
        {ended !== undefined &&
          (ended === 1 ? "1 other session was signed out." : `${ended} other sessions were signed out.`)}
      </p>
      {others.length > 0 && (
        <Button variant="secondary" onClick={() => setAsking(true)}>
          Sign out everywhere else
        </Button>
      )}
      <p className="text-sm text-muted">
        If you do not recognise a session, sign out everywhere else, and then check your{" "}
        <Link href="/api-keys" className="text-action underline">
          API keys
        </Link>
        : they keep working until you revoke them. If you are signed out again and again, choose
        “Sign out everywhere else” when you sign in.
      </p>
      {asking && (
        <Confirm
          title="Sign out everywhere else?"
          action="Sign out everywhere else"
          danger
          pending={end.isPending}
          error={end.error}
          onConfirm={() =>
            end.mutate(undefined, {
              onSuccess: () => {
                flushSync(() => setAsking(false)); // the button that had the focus goes away
                result.current?.focus();
              },
            })
          }
          onCancel={() => {
            setAsking(false);
            end.reset();
          }}
        >
          <p>All other browsers have to sign in again. This one stays signed in.</p>
        </Confirm>
      )}
    </Section>
  );
}

const CELL = "px-4 py-3";

function SessionTable({ sessions }: { sessions: OpenSession[] }) {
  return (
    <div className="overflow-x-auto rounded border border-line bg-paper">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-line text-muted">
          <tr>
            {["Session", "Signed in", "Last used"].map((name) => (
              <th key={name} scope="col" className={`${CELL} font-medium whitespace-nowrap`}>
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {sessions.map(({ created_at, last_seen_at, current }, index) => (
            <tr key={index}>
              <th scope="row" className={`${CELL} font-medium`}>
                {current ? "This browser" : "Another browser"}
              </th>
              <td className={CELL}>
                <Time value={created_at} />
              </td>
              <td className={CELL}>
                <Time value={last_seen_at} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
