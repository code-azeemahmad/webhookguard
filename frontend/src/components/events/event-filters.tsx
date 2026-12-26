"use client";

import { useRouter } from "next/navigation";
import type { FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Select } from "@/components/ui/select";
import type { Endpoint } from "@/lib/endpoints";
import type { EventFilters as Filters } from "@/lib/events";

import { addressOf, filtersFrom, fromLocalField, toLocalField } from "./filters";
import { STATUS_NAMES } from "./wording";

type Props = { filters: Filters; endpoints: Endpoint[] };

/** Render it with a key made of the filters: its fields then follow the browser's back button. */
export function EventFilters({ filters, endpoints }: Props) {
  const router = useRouter();
  const names: Record<string, string> = Object.fromEntries(endpoints.map((e) => [e.id, e.name]));
  const chosen = filters.endpoint_id;
  if (chosen && !names[chosen]) names[chosen] = "Deleted or unknown endpoint";

  const apply = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) ?? "");
    const params = new URLSearchParams({
      status: text("status"),
      endpoint_id: text("endpoint_id"),
      received_from: fromLocalField(text("from")) ?? "",
      received_to: fromLocalField(text("to")) ?? "",
    });
    router.push(addressOf(filtersFrom(params)));
  };

  return (
    <form
      onSubmit={apply}
      aria-label="Filter events"
      className="grid items-end gap-4 sm:grid-cols-2 lg:grid-cols-[1fr_1fr_1fr_1fr_auto]"
    >
      <Select
        label="Status"
        name="status"
        defaultValue={filters.status ?? ""}
        options={{ "": "All", ...STATUS_NAMES }}
      />
      <Select
        label="Endpoint"
        name="endpoint_id"
        defaultValue={chosen ?? ""}
        options={{ "": "All", ...names }}
      />
      <Field
        label="Received from (your time)"
        type="datetime-local"
        name="from"
        defaultValue={toLocalField(filters.received_from)}
      />
      <Field
        label="Received before (your time)"
        type="datetime-local"
        name="to"
        defaultValue={toLocalField(filters.received_to)}
      />
      <div className="flex gap-3">
        <Button type="submit" variant="secondary">
          Filter
        </Button>
        {Object.keys(filters).length > 0 && (
          <Button variant="secondary" onClick={() => router.push("/events")}>
            Clear
          </Button>
        )}
      </div>
    </form>
  );
}
