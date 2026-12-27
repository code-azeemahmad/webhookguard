"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import type { UseMutationResult } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { ErrorAlert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field } from "@/components/ui/field";
import { validationMessages } from "@/lib/api";
import type { Credentials, User } from "@/lib/session";

const MIN_PASSWORD = 12;
const MAX_PASSWORD = 128;

const signInSchema = z.object({
  email: z.string().trim().min(1, "Enter your email address."),
  password: z.string().min(1, "Enter your password."),
  end_other_sessions: z.boolean().optional(),
});
/** Counted as the API does, for which an emoji is one character. */
const characters = (password: string) => [...password.normalize("NFKC")].length;

// The API has the last word; these save a round trip.
export const newPassword = z
  .string()
  .refine((text) => characters(text) >= MIN_PASSWORD, `Use at least ${MIN_PASSWORD} characters.`)
  .refine((text) => characters(text) <= MAX_PASSWORD, `Use at most ${MAX_PASSWORD} characters.`);
export const NEW_PASSWORD_HINT = `At least ${MIN_PASSWORD} characters.`;

const registerSchema = z.object({
  email: z
    .string()
    .trim()
    .regex(/^[^\s@]+@[^\s@]+$/, "Enter an email address, such as ada@example.com."),
  password: newPassword,
});

const FIELDS = ["email", "password"] as const;

type Props<Result> = {
  purpose: "sign-in" | "register";
  mutation: UseMutationResult<Result, Error, Credentials>;
  onDone: (result: Result) => void;
};

export function CredentialsForm<Result extends User | null>({
  purpose,
  mutation,
  onDone,
}: Props<Result>) {
  const registering = purpose === "register";
  const { register, handleSubmit, formState, setError } = useForm<Credentials>({
    resolver: zodResolver(registering ? registerSchema : signInSchema),
    defaultValues: { email: "", password: "", ...(!registering && { end_other_sessions: false }) },
  });
  const { errors } = formState;
  const refused = validationMessages(mutation.error, FIELDS);
  const shownAtFields = refused.size > 0 && !refused.has("");

  const submit = handleSubmit((credentials) =>
    mutation.mutate(credentials, {
      onSuccess: onDone,
      onError: (error) => {
        for (const [field, message] of validationMessages(error, FIELDS)) {
          if (field) setError(field as keyof Credentials, { message });
        }
      },
    }),
  );

  return (
    <form
      noValidate
      // Without JavaScript the browser would otherwise put the password into the address.
      method="post"
      className="space-y-5"
      onSubmit={submit}
    >
      {!shownAtFields && <ErrorAlert error={mutation.error} />}
      <Field
        label="Email"
        type="email"
        autoComplete="email"
        error={errors.email?.message}
        {...register("email")}
      />
      <Field
        label="Password"
        type="password"
        autoComplete={registering ? "new-password" : "current-password"}
        hint={registering ? NEW_PASSWORD_HINT : undefined}
        error={errors.password?.message}
        {...register("password")}
      />
      {!registering && (
        <Checkbox label="Sign out everywhere else" {...register("end_other_sessions")} />
      )}
      <Button type="submit" pending={mutation.isPending} className="w-full">
        {registering ? "Create account" : "Sign in"}
      </Button>
    </form>
  );
}
