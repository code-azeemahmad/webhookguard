"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useState } from "react";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Select } from "@/components/ui/select";
import type { Endpoint } from "@/lib/endpoints";
import type { EventFilters as Filters } from "@/lib/events";

import { addressOf, filtersFrom, fromLocalField, toLocalField } from "./filters";
import { STATUS_NAMES } from "./wording";

type Props = { filters: Filters; endpoints: Endpoint[] };

const fieldsOf = (filters: Filters) => ({
  status: filters.status ?? "",
  endpoint: filters.endpoint_id ?? "",
  from: toLocalField(filters.received_from),
  to: toLocalField(filters.received_to),
});

export function EventFilters({ filters, endpoints }: Props) {
  const router = useRouter();
  const [fields, setFields] = useState(() => fieldsOf(filters));
  // The address has changed, for example with the back button: follow it.
  const address = addressOf(filters);
  const [shown, setShown] = useState(address);
  if (shown !== address) {
    setShown(address);
    setFields(fieldsOf(filters));
  }
  const field = (name: keyof typeof fields) => ({
    value: fields[name],
    onChange: ({ target }: { target: { value: string } }) =>
      setFields((current) => ({ ...current, [name]: target.value })),
  });

  const names: Record<string, string> = Object.fromEntries(endpoints.map((e) => [e.id, e.name]));
  const chosen = fields.endpoint;
  if (chosen && !names[chosen]) names[chosen] = "Deleted or unknown endpoint";

  const apply = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const params = new URLSearchParams({
      status: fields.status,
      endpoint_id: fields.endpoint,
      received_from: fromLocalField(fields.from) ?? "",
      received_to: fromLocalField(fields.to) ?? "",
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
        {...field("status")}
        options={{ "": "All", ...STATUS_NAMES }}
      />
      <Select
        label="Endpoint"
        {...field("endpoint")}
        options={{ "": "All", ...names }}
      />
      <Field
        label="Received from (your time)"
        type="datetime-local"
        {...field("from")}
      />
      <Field
        label="Received before (your time)"
        type="datetime-local"
        {...field("to")}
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
