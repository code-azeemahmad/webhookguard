import { ApiError, errorMessage, validationMessages } from "@/lib/api";

/** An error of the API, with the ID that support needs to find it in the logs. */
export function ErrorAlert({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (!error) return null;
  const requestId = error instanceof ApiError && error.status >= 500 ? error.requestId : null;
  const details = [...validationMessages(error, []).values()];
  return (
    <div role="alert" className="rounded border border-dead bg-dead-wash px-4 py-3 text-sm">
      <p>{errorMessage(error)}</p>
      {details.map((detail) => (
        <p key={detail}>{detail}</p>
      ))}
      {requestId && (
        <p className="mt-1 text-muted">
          Request ID for support: <code className="font-mono break-all">{requestId}</code>
        </p>
      )}
      {onRetry && (
        <button type="button" onClick={onRetry} className="mt-2 font-medium underline">
          Try again
        </button>
      )}
    </div>
  );
}
