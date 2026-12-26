"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { type Event, useReplay } from "@/lib/events";

/** Only finished events can be replayed. Cancelled ones belong to a deleted endpoint. */
export function Replay({ event }: { event: Event }) {
  const replay = useReplay(event.id);
  const [asking, setAsking] = useState(false);
  const close = () => {
    setAsking(false);
    replay.reset();
  };
  const possible = event.status === "delivered" || event.status === "dead";
  if (!possible && !asking) return null;
  return (
    <>
      <Button onClick={() => setAsking(true)}>Replay</Button>
      {asking && (
        <Confirm
          title="Replay this event?"
          action="Replay event"
          pending={replay.isPending}
          error={replay.error}
          onConfirm={() => replay.mutate(undefined, { onSuccess: close })}
          onCancel={close}
        >
          <p>
            The stored request is sent again, to the endpoint&apos;s current destination and with
            its current settings. The attempts so far stay in the history.
          </p>
          {event.status === "delivered" && (
            <p>
              Your server has already accepted this event. Unless it ignores event IDs that it
              knows, it will process it twice.
            </p>
          )}
        </Confirm>
      )}
    </>
  );
}
