"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { NEW_PASSWORD_HINT, newPassword } from "@/components/credentials-form";
import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Section } from "@/components/ui/section";
import { ApiError, validationMessages } from "@/lib/api";
import { type PasswordChange, useChangePassword } from "@/lib/sessions";

const FIELDS = ["current_password", "new_password"] as const;

const schema = z.object({
  current_password: z.string().min(1, "Enter your current password."),
  new_password: newPassword,
});

/** What to say at which field. Empty if the error belongs to neither. */
function fieldMessages(error: unknown): Map<string, string> {
  if (error instanceof ApiError && error.code === "WRONG_PASSWORD") {
    return new Map([["current_password", error.message]]);
  }
  return validationMessages(error, FIELDS);
}

export function ChangePassword({ email }: { email: string }) {
  const change = useChangePassword();
  const [changed, setChanged] = useState(false);
  const { register, handleSubmit, formState, setError, reset } = useForm<PasswordChange>({
    resolver: zodResolver(schema),
    defaultValues: { current_password: "", new_password: "" },
  });
  const { errors } = formState;
  const refused = fieldMessages(change.error);
  const shownAtFields = refused.size > 0 && !refused.has("");

  const submit = handleSubmit((values) =>
    change.mutate(values, {
      onSuccess: () => {
        reset();
        change.reset(); // it would keep the passwords for as long as the page is open
        setChanged(true);
      },
      onError: (error) => {
        for (const [field, message] of fieldMessages(error)) {
          if (field) setError(field as keyof PasswordChange, { message }, { shouldFocus: true });
        }
      },
    }),
  );

  return (
    <Section title="Change your password">
      <p className="text-sm text-muted">
        All other browsers have to sign in again. API keys keep working.
      </p>
      <form noValidate method="post" className="max-w-sm space-y-5" onSubmit={(event) => {
          event.preventDefault();
          if (change.isPending) return;
          setChanged(false);
          change.reset();
          void submit(event);
        }}>
        {!shownAtFields && <ErrorAlert error={change.error} />}
        {/* Tells password managers which account this is. */}
        <input type="text" autoComplete="username" value={email} readOnly hidden />
        <Field
          label="Current password"
          type="password"
          autoComplete="current-password"
          error={errors.current_password?.message}
          {...register("current_password")}
        />
        <Field
          label="New password"
          type="password"
          autoComplete="new-password"
          hint={NEW_PASSWORD_HINT}
          error={errors.new_password?.message}
          {...register("new_password")}
        />
        <Button type="submit" pending={change.isPending}>
          Change password
        </Button>
        <p role="status">{changed && "Your password was changed."}</p>
      </form>
    </Section>
  );
}
