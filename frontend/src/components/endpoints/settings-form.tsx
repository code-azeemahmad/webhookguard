"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useEffect, useEffectEvent, useState } from "react";
import { useForm, useWatch } from "react-hook-form";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Lines } from "@/components/ui/lines";
import { Select } from "@/components/ui/select";
import { validationMessages } from "@/lib/api";
import type { DedupeStrategy, Endpoint, EndpointSettings } from "@/lib/endpoints";

import {
  changesOnly,
  EMPTY,
  FIELDS,
  mergeLines,
  type SettingsForm,
  settingsSchema,
  toForm,
  toSettings,
} from "./settings";

const DEDUPE_OPTIONS: Record<DedupeStrategy, string> = {
  none: "Keep every request",
  stripe: "Stripe: by event ID",
  github: "GitHub: by delivery ID",
  shopify: "Shopify: by webhook ID",
  header: "By a header of the request",
};

type Props = {
  /** Without one, the form is for a new endpoint. */
  endpoint?: Endpoint;
  submitLabel: string;
  /** For an existing endpoint, only the changed settings. */
  save: (settings: EndpointSettings) => Promise<Endpoint>;
  error: unknown;
};

export function SettingsFields({ endpoint, submitLabel, save, error }: Props) {
  const isNew = !endpoint;
  const form = useForm<SettingsForm>({
    resolver: zodResolver(settingsSchema(isNew)),
    defaultValues: endpoint ? toForm(endpoint) : EMPTY,
  });
  const { register, handleSubmit, formState, control, reset, setError } = form;
  const [saved, setSaved] = useState(false);
  const { errors, isSubmitting, isDirty, dirtyFields, defaultValues } = formState;
  const strategy = useWatch({ control, name: "dedupe_strategy" });
  const refusedFields = [...validationMessages(error, FIELDS).keys()];
  const shownAtFields = refusedFields.length > 0 && !refusedFields.includes("");

  /** Takes over the API's values, except in fields that no longer hold what they did in `before`. */
  const takeOver = (current: Endpoint, before: Partial<SettingsForm>) => {
    const typed = { ...form.getValues() };
    const latest = toForm(current);
    if (typed.hidden_fields !== before.hidden_fields) {
      // A name added elsewhere must not get lost: its values would be shown again.
      typed.hidden_fields = mergeLines(
        before.hidden_fields ?? "",
        typed.hidden_fields,
        latest.hidden_fields,
      );
    }
    reset(latest, { keepErrors: true });
    for (const name of Object.keys(typed) as (keyof SettingsForm)[]) {
      if (typed[name] !== before[name]) form.setValue(name, typed[name], { shouldDirty: true });
    }
  };
  // The endpoint was changed elsewhere, or loaded again.
  const onEndpoint = useEffectEvent((current: Endpoint) => takeOver(current, defaultValues ?? {}));
  useEffect(() => {
    if (endpoint) onEndpoint(endpoint);
  }, [endpoint]);

  const submit = handleSubmit(async (values) => {
    const settings = toSettings(values);
    const sent = form.getValues();
    setSaved(false);
    try {
      const answer = await save(
        (isNew ? settings : changesOnly(settings, dirtyFields)) as EndpointSettings,
      );
      if (isNew) return;
      takeOver(answer, sent);
      setSaved(true);
    } catch (refusal) {
      for (const [field, message] of validationMessages(refusal, FIELDS)) {
        if (field) setError(field as keyof SettingsForm, { message });
      }
    }
  });
  const optional = isNew ? " Leave empty for the default." : "";

  return (
    <form noValidate method="post" className="space-y-5" onSubmit={submit}>
      {!shownAtFields && <ErrorAlert error={error} />}
      <Field label="Name" error={errors.name?.message} {...register("name")} />
      <Field
        label="Destination address"
        type="url"
        inputMode="url"
        placeholder="https://"
        hint="Where the webhooks are sent. A public https address, on port 443 or 8443."
        error={errors.destination_url?.message}
        {...register("destination_url")}
      />
      <Field
        label="Attempts"
        inputMode="numeric"
        hint={`How often to try in total before giving up, from 1 to 20.${optional}`}
        error={errors.max_attempts?.message}
        {...register("max_attempts")}
      />
      <Field
        label="Timeout in seconds"
        inputMode="numeric"
        hint={`How long the destination may take to answer, from 1 to 30.${optional}`}
        error={errors.timeout_seconds?.message}
        {...register("timeout_seconds")}
      />
      <Select
        label="Repeated requests"
        hint="Providers sometimes send the same event twice. The second one can be left out."
        options={DEDUPE_OPTIONS}
        {...register("dedupe_strategy")}
      />
      {strategy === "header" && (
        <Field
          label="Header name"
          hint="A header with a different value for every event."
          error={errors.dedupe_header?.message}
          {...register("dedupe_header")}
        />
      )}
      <Lines
        label="Fields to hide"
        hint="Their values are not shown in the dashboard, but still delivered. One name on each line, such as tax_id, without a path. Passwords, tokens and signatures are always hidden."
        error={errors.hidden_fields?.message}
        {...register("hidden_fields")}
      />
      <div className="flex items-center gap-3">
        <Button type="submit" pending={isSubmitting} disabled={!isNew && !isDirty}>
          {submitLabel}
        </Button>
        <p role="status" className="text-sm text-muted">
          {saved && !isDirty && "Saved."}
        </p>
      </div>
    </form>
  );
}
