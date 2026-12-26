"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";

import { CredentialsForm } from "@/components/credentials-form";
import { useSignIn } from "@/lib/session";

export function SignIn({ next }: { next: string }) {
  const router = useRouter();
  const signIn = useSignIn();
  return (
    <>
      <h1 className="mt-6 mb-6 text-2xl font-semibold">Sign in</h1>
      <CredentialsForm purpose="sign-in" mutation={signIn} onDone={() => router.replace(next)} />
      <p className="mt-6 text-sm">
        No account yet?{" "}
        <Link href="/register" className="font-medium text-action underline">
          Create an account
        </Link>
      </p>
    </>
  );
}
