---
name: security-review
description: Review WebhookGuard for SSRF, tenant isolation, secret handling, signature verification, and abuse controls.
---

# Security review workflow

1. Identify untrusted inputs: capture requests, tokens, headers, query strings, payloads, destination URLs, and dashboard parameters.
2. Trace authorization from API route through service and repository.
3. Trace destination resolution through the actual HTTP connection path.
4. Verify IPv4/IPv6, DNS rebinding, redirects, metadata ranges, timeouts, and egress policy.
5. Verify raw-body signature checks, constant-time comparison, and timestamp tolerance.
6. Check secret hashing/encryption/rotation and UI/log redaction.
7. Check request limits, rate limits, replay protection, and audit records.
8. Add or recommend tests for each concrete risk.
9. Rank findings by severity and cite exact files/lines.
10. Never claim a control exists merely because a documentation file says it should.
