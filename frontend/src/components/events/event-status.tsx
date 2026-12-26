import type { EventStatus } from "@/lib/events";

import { STATUS_NAMES } from "./wording";

const WAITING = "bg-waiting-wash text-waiting";
const LOOKS: Record<EventStatus, string> = {
  pending: WAITING,
  processing: WAITING,
  retry_scheduled: WAITING,
  delivered: "bg-delivered-wash text-delivered",
  dead: "bg-dead-wash text-dead",
  cancelled: "bg-wash text-muted",
};

export function EventStatusLabel({ status }: { status: EventStatus }) {
  return (
    <span className={`rounded px-2 py-1 text-sm font-medium whitespace-nowrap ${LOOKS[status]}`}>
      {STATUS_NAMES[status]}
    </span>
  );
}
