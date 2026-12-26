import type { Metadata } from "next";

import { SignIn } from "@/components/sign-in";
import { safeNext } from "@/lib/redirect";

export const metadata: Metadata = { title: "Sign in" };

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string | string[] }>;
}) {
  const { next } = await searchParams;
  return <SignIn next={safeNext(typeof next === "string" ? next : null)} />;
}
