"use client";

import type { ReactNode } from "react";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Time } from "@/components/ui/time";
import { type Attempt, type Event, isUnfinished, useAttempts } from "@/lib/events";

import { HeaderList, Payload } from "./payload";
import { attemptText, duration } from "./wording";

const MARKS: Record<Attempt["status"], { look: string; name: string }> = {
  started: { look: "border-2 border-waiting bg-paper", name: "In progress" },
  succeeded: { look: "bg-delivered", name: "Delivered" },
  failed: { look: "bg-dead", name: "Failed" },
  lost: { look: "bg-dead", name: "Interrupted" },
  not_sent: { look: "border-2 border-muted bg-paper", name: "Not sent" },
};

/**
 * What happened to an event, in order. The waits between the attempts are part of the story, so
 * they are on the line too.
 */
export function Timeline({ event, paused }: { event: Event; paused: boolean }) {
  const attempts = useAttempts(event);
  const known = attempts.data ?? [];
  const generations = [...new Set([...known.map((attempt) => attempt.generation), event.generation])];

  if (attempts.isPending) return <p role="status">Loading attempts…</p>;
  return (
    <div className="space-y-6">
      <ErrorAlert error={attempts.error} onRetry={() => void attempts.refetch()} />
      {generations.map((generation) => {
        const own = known.filter((attempt) => attempt.generation === generation);
        const next = generation === event.generation && !attempts.hasNextPage && nextStep(event, paused);
        return (
          <div key={generation}>
            {(generations.length > 1 || generation > 1) && (
              <h3 className="mb-3 font-medium">
                {generation === 1 ? "First delivery" : `Replay ${generation - 1}`}
              </h3>
            )}
            {own.length === 0 && !next && !attempts.isFetching && !attempts.error && !attempts.hasNextPage && <p>No attempt was made.</p>}
            <ol className="ml-1.5 border-l-2 border-line">
              {own.map((attempt, index) => (
                <AttemptItem key={attempt.id} attempt={attempt} previous={own[index - 1]} />
              ))}
              {next && <Item mark="border-2 border-dashed border-waiting bg-paper">{next}</Item>}
            </ol>
          </div>
        );
      })}
      {attempts.hasNextPage && (
        <Button
          variant="secondary"
          pending={attempts.isFetchingNextPage}
          onClick={() => void attempts.fetchNextPage()}
        >
          Show more attempts
        </Button>
      )}
    </div>
  );
}

function nextStep(event: Event, paused: boolean): ReactNode {
  // One that is being sent now is finished first.
  if (paused && event.status !== "processing" && isUnfinished(event)) {
    return <p>Held until you resume the endpoint</p>;
  }
  if (event.status === "retry_scheduled" && event.next_attempt_at) {
    return (
      <p>
        Next attempt planned for <Time value={event.next_attempt_at} />
      </p>
    );
  }
  return event.status === "pending" ? <p>Waiting to be sent</p> : null;
}

type ItemProps = { mark: string; before?: ReactNode; children: ReactNode };

/** `before` stands above the mark: it belongs to the time since the last item. */
function Item({ mark, before, children }: ItemProps) {
  return (
    <li className="pb-6 pl-6 last:pb-0">
      {before && <div className="mb-6 text-sm text-muted">{before}</div>}
      <div className="relative">
        <span aria-hidden className={`absolute top-1.5 -left-[31px] size-3 rounded-full ${mark}`} />
        {children}
      </div>
    </li>
  );
}

function AttemptItem({ attempt, previous }: { attempt: Attempt; previous?: Attempt }) {
  const { look, name } = MARKS[attempt.status];
  const { response } = attempt;
  const waited =
    previous?.completed_at && Date.parse(attempt.started_at) - Date.parse(previous.completed_at);
  return (
    <Item mark={look} before={!!waited && waited > 0 && `${duration(waited)} later`}>
      <p>
        <span className="font-medium">
          Attempt {attempt.attempt_number}: {name}
        </span>
      </p>
      <p>{attemptText(attempt)}.</p>
      <p className="text-sm text-muted">
        <Time value={attempt.started_at} />
        {attempt.duration_ms !== null && `, took ${duration(attempt.duration_ms)}`}
      </p>
      {response && (response.headers.length > 0 || response.body_excerpt) && (
        <details className="mt-2">
          <summary className="cursor-pointer text-sm text-action underline">
            Answer of the destination
          </summary>
          <div className="mt-3 space-y-3">
            <HeaderList headers={response.headers} />
            {response.body_excerpt && (
              <Payload label="Beginning of the answer" text={response.body_excerpt} />
            )}
          </div>
        </details>
      )}
    </Item>
  );
}
