const FORMAT = new Intl.DateTimeFormat("en", {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
  timeZoneName: "short",
});

/** A moment in the reader's time zone, which is named. The exact value is in the tooltip. */
export function Time({ value }: { value: string }) {
  return (
    <time dateTime={value} title={value} className="tabular-nums">
      {FORMAT.format(new Date(value))}
    </time>
  );
}
