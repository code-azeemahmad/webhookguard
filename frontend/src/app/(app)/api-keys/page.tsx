import type { Metadata } from "next";

import { ApiKeys } from "@/components/api-keys/api-keys";

export const metadata: Metadata = { title: "API keys" };

export default function ApiKeysPage() {
  return <ApiKeys />;
}
