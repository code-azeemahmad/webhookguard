import type { Header } from "@/lib/events";

/** Text that strangers sent. React shows it as text; never put it into the page as markup. */
export function Payload({ label, text }: { label: string; text: string }) {
  return (
    <pre
      // Focusable, so that it can be scrolled with the keyboard.
      tabIndex={0}
      role="region"
      aria-label={label}
      className="max-h-96 overflow-auto rounded border border-line bg-paper p-4 font-mono text-sm break-all whitespace-pre-wrap"
    >
      {text}
    </pre>
  );
}

export function HeaderList({ headers }: { headers: Header[] }) {
  if (headers.length === 0) return <p className="text-sm text-muted">No headers.</p>;
  return (
    <dl className="grid gap-x-6 gap-y-1 font-mono text-sm sm:grid-cols-[max-content_1fr]">
      {headers.map(([name, value], index) => (
        // A header can occur more than once.
        <div key={index} className="contents">
          <dt className="text-muted">{name}</dt>
          <dd className="min-w-0 break-all">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
