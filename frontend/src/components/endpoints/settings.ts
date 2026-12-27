import { z } from "zod";

import { DEDUPE_STRATEGIES, type Endpoint, type EndpointSettings } from "@/lib/endpoints";

const MAX_NAME = 100;
const MAX_ATTEMPTS = 20;
const MAX_TIMEOUT_SECONDS = 30;
const MAX_HIDDEN_FIELDS = 50;

/** `typed` came from `before`, which has meanwhile become `current`: keeps both changes. */
export function mergeLines(before: string, typed: string, current: string): string {
  if (current === before) return typed;
  const [old, mine, theirs] = [before, typed, current].map(linesOf);
  const kept = theirs.filter((line) => mine.includes(line) || !old.includes(line));
  const added = mine.filter((line) => !old.includes(line) && !theirs.includes(line));
  return [...kept, ...added].join("\n");
}

const linesOf = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

const wholeNumber = (max: number) => {
  const message = `Enter a whole number from 1 to ${max}.`;
  return z
    .string()
    .trim()
    .refine((text) => /^\d+$/.test(text) && Number(text) >= 1 && Number(text) <= max, message);
};

/** The API checks everything again, and more. These save a round trip for the usual mistakes. */
export function settingsSchema(isNew: boolean) {
  const number = (max: number) =>
    isNew ? z.union([z.literal(""), wholeNumber(max)]) : wholeNumber(max);
  return z
    .object({
      name: z
        .string()
        .trim()
        .min(1, "Enter a name.")
        .max(MAX_NAME, `Use at most ${MAX_NAME} characters.`),
      destination_url: z
        .string()
        .trim()
        .regex(/^https:\/\/./i, "Enter an address that starts with https://."),
      max_attempts: number(MAX_ATTEMPTS),
      timeout_seconds: number(MAX_TIMEOUT_SECONDS),
      dedupe_strategy: z.enum(DEDUPE_STRATEGIES),
      dedupe_header: z.string().trim(),
      hidden_fields: z
        .string()
        .refine(
          (text) => linesOf(text).length <= MAX_HIDDEN_FIELDS,
          `Use at most ${MAX_HIDDEN_FIELDS} names.`,
        ),
    })
    .refine((form) => form.dedupe_strategy !== "header" || form.dedupe_header !== "", {
      path: ["dedupe_header"],
      message: "Enter the name of the header.",
    });
}

/** What is in the form's fields: text, also for the numbers. */
export type SettingsForm = z.infer<ReturnType<typeof settingsSchema>>;
export const FIELDS = [
  "name",
  "destination_url",
  "max_attempts",
  "timeout_seconds",
  "dedupe_header",
  "hidden_fields",
] as const satisfies readonly (keyof SettingsForm)[];

export const EMPTY: SettingsForm = {
  name: "",
  destination_url: "",
  max_attempts: "",
  timeout_seconds: "",
  dedupe_strategy: "none",
  dedupe_header: "",
  hidden_fields: "",
};

export function toForm(endpoint: Endpoint): SettingsForm {
  return {
    name: endpoint.name,
    destination_url: endpoint.destination_url,
    max_attempts: String(endpoint.max_attempts),
    timeout_seconds: String(endpoint.timeout_seconds),
    dedupe_strategy: endpoint.dedupe_strategy,
    dedupe_header: endpoint.dedupe_header ?? "",
    hidden_fields: endpoint.hidden_fields.join("\n"),
  };
}

/** Empty numbers are left out: the API then uses its defaults. */
export function toSettings(form: SettingsForm): EndpointSettings {
  return {
    name: form.name,
    destination_url: form.destination_url,
    ...(form.max_attempts && { max_attempts: Number(form.max_attempts) }),
    ...(form.timeout_seconds && { timeout_seconds: Number(form.timeout_seconds) }),
    dedupe_strategy: form.dedupe_strategy,
    ...(form.dedupe_strategy === "header" && { dedupe_header: form.dedupe_header }),
    hidden_fields: linesOf(form.hidden_fields),
  };
}

/** Only what the person changed, so that a change made elsewhere meanwhile is not undone. */
export function changesOnly(
  settings: EndpointSettings,
  dirty: Partial<Record<keyof SettingsForm, boolean>>,
): Partial<EndpointSettings> {
  const dedupe = dirty.dedupe_strategy || dirty.dedupe_header;
  return {
    ...(dirty.name && { name: settings.name }),
    ...(dirty.destination_url && { destination_url: settings.destination_url }),
    ...(dirty.max_attempts && { max_attempts: settings.max_attempts }),
    ...(dirty.timeout_seconds && { timeout_seconds: settings.timeout_seconds }),
    // The API takes these two together.
    ...(dedupe && { dedupe_strategy: settings.dedupe_strategy }),
    ...(dedupe && settings.dedupe_header && { dedupe_header: settings.dedupe_header }),
    ...(dirty.hidden_fields && { hidden_fields: settings.hidden_fields }),
  };
}
