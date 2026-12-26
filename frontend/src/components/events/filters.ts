import { EVENT_STATUSES, type EventFilters, type EventStatus } from "@/lib/events";

const isStatus = (text: string): text is EventStatus =>
  (EVENT_STATUSES as readonly string[]).includes(text);
const isMoment = (text: string) => !Number.isNaN(Date.parse(text));

/** The filters are in the address, so that they survive a reload and can be sent to someone. */
export function filtersFrom(params: URLSearchParams): EventFilters {
  const status = params.get("status") ?? "";
  const endpoint = params.get("endpoint_id");
  const from = params.get("received_from") ?? "";
  const to = params.get("received_to") ?? "";
  return {
    ...(isStatus(status) && { status }),
    ...(endpoint && { endpoint_id: endpoint }),
    ...(isMoment(from) && { received_from: new Date(from).toISOString() }),
    ...(isMoment(to) && { received_to: new Date(to).toISOString() }),
  };
}

export function addressOf(filters: EventFilters): string {
  const set = Object.entries(filters).filter(([, value]) => value);
  return set.length ? `/events?${new URLSearchParams(set)}` : "/events";
}

const two = (value: number) => String(value).padStart(2, "0");

/** For a field of the type datetime-local, which knows no time zones: the reader's time. */
export function toLocalField(moment: string | undefined): string {
  if (!moment) return "";
  const at = new Date(moment);
  const day = `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}`;
  return `${day}T${two(at.getHours())}:${two(at.getMinutes())}`;
}

export function fromLocalField(text: string): string | undefined {
  return isMoment(text) ? new Date(text).toISOString() : undefined;
}
