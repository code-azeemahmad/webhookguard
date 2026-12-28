import { defineCloudflareConfig } from "@opennextjs/cloudflare";

// No cache: every page is rendered for its own request (src/proxy.ts).
export default defineCloudflareConfig();
