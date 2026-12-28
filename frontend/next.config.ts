import type { NextConfig } from "next";

const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "same-origin" },
  { key: "Permissions-Policy", value: "camera=(), geolocation=(), microphone=()" },
];

// Without it the dashboard would look for the API on its own host, where there is none (ADR-059).
if (process.env.VERCEL_ENV === "production" && !process.env.NEXT_PUBLIC_API_ORIGIN) {
  throw new Error("Set NEXT_PUBLIC_API_ORIGIN in the Vercel project");
}

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  images: { unoptimized: true }, // no image endpoint to attack: there are no images
  headers: async () => [{ source: "/:path*", headers: securityHeaders }],
  // Only for `npm run dev`. Elsewhere Nginx sends these paths to the API.
  rewrites: async () =>
    process.env.NODE_ENV === "development"
      ? [{ source: "/api/:path*", destination: "http://localhost:8080/api/:path*" }]
      : [],
  turbopack: { rules: { "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" } } },
};

export default nextConfig;
