import { Button } from "./button";
import { Time } from "./time";

type Props = { at: number; outdated: boolean; pending: boolean; onRefresh: () => void };

/** How old the data below is, and a way to renew it. */
export function AsOf({ at, outdated, pending, onRefresh }: Props) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-muted">
      <p role="status">
        As of <Time value={new Date(at).toISOString()} />
        {outdated && ". This may be out of date."}
      </p>
      <Button variant="secondary" pending={pending} onClick={onRefresh}>
        Refresh
      </Button>
    </div>
  );
}
