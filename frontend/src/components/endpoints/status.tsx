import type { Endpoint } from "@/lib/endpoints";

export function EndpointStatus({ status }: { status: Endpoint["status"] }) {
  const active = status === "active";
  return (
    <span className="inline-flex items-center gap-2 text-sm">
      <span
        aria-hidden
        className={`size-2.5 rounded-full ${active ? "bg-delivered" : "border-2 border-waiting"}`}
      />
      {active ? "Active" : "Paused"}
    </span>
  );
}
