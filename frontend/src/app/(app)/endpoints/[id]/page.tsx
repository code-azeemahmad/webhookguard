import type { Metadata } from "next";

import { EndpointDetail } from "@/components/endpoints/endpoint-detail";

export const metadata: Metadata = { title: "Endpoint" };

export default async function EndpointPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <EndpointDetail key={id} id={id} />;
}
