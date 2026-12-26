"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ShownOnce } from "@/components/ui/shown-once";
import { useCreateEndpoint } from "@/lib/endpoints";

import { SettingsFields } from "./settings-form";

export function NewEndpoint() {
  const router = useRouter();
  const create = useCreateEndpoint();
  const [issued, setIssued] = useState<{ id: string; url: string } | null>(null);

  if (issued) {
    return (
      <div className="max-w-2xl space-y-6">
        <h1 className="text-2xl font-semibold">Endpoint created</h1>
        <ShownOnce
          key={issued.url}
          label="Capture address"
          value={issued.url}
          hint="Enter this address at the sender. Copy it now: it is not shown again. Anyone who has it can send events to you, so treat it like a password."
          onDone={() => router.replace(`/endpoints/${issued.id}`)}
        />
      </div>
    );
  }
  return (
    <div className="max-w-xl space-y-6">
      <h1 className="text-2xl font-semibold">Create endpoint</h1>
      <SettingsFields
        submitLabel="Create endpoint"
        error={create.error}
        save={async (settings) => {
          const endpoint = await create.mutateAsync(settings);
          setIssued({ id: endpoint.id, url: endpoint.capture_url });
          return endpoint;
        }}
      />
    </div>
  );
}
