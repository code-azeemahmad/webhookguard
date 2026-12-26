"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";

import { CredentialsForm } from "@/components/credentials-form";
import { useRegister } from "@/lib/session";

export function Register() {
  const router = useRouter();
  const register = useRegister();
  return (
    <>
      <h1 className="mt-6 text-2xl font-semibold">Create an account</h1>
      <p className="mt-2 mb-6 text-sm text-muted">
        Keep your password safe: it cannot be reset by email yet.
      </p>
      <CredentialsForm
        purpose="register"
        mutation={register}
        onDone={(user) => router.replace(user ? "/endpoints" : "/login?created=1")}
      />
      <p className="mt-6 text-sm">
        Already have an account?{" "}
        <Link href="/login" className="font-medium text-action underline">
          Sign in
        </Link>
      </p>
    </>
  );
}
