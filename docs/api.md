# REST API Contract

Base path: `/api/v1`. Authenticated dashboard APIs are separate from public webhook ingestion. All resource operations must enforce tenant ownership server-side.

Every answer from the API has an `X-Request-ID` header. Quote it when you ask for support. Answers that Nginx gives itself, such as its own `429` and `413`, do not have one.

## Authentication
| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/register` | Create account |
| POST | `/auth/login` | Authenticate |
| POST | `/auth/logout` | Revoke session |
| GET | `/auth/me` | Current user |
| POST | `/auth/password` | Change the password |
| GET | `/auth/sessions` | Open sessions of the account |
| POST | `/auth/sessions/end-others` | End all sessions but this one |
| POST | `/api-keys` | Generate key (show plaintext once) |
| GET | `/api-keys` | List keys, never reveal secret |
| DELETE | `/api-keys/{key_id}` | Revoke key |

Sessions use an `HttpOnly` cookie (ADR-015); there is no refresh endpoint. State-changing cookie-authenticated requests must carry the `Origin` of the dashboard: `DASHBOARD_ORIGIN`, or `PUBLIC_BASE_URL` if that is not set (ADR-059). Programmatic access uses API keys (`Authorization: Bearer`).

### Endpoint contract (implemented, T014, ADR-018)
- Accepts a dashboard session or an API key, except that only a session may change a destination, a capture token, a signing secret or the checking of signatures. All `/endpoints` responses send `Cache-Control: no-store`.
- Endpoint object: `{"id","name","destination_url","capture_token_prefix","max_attempts","timeout_seconds","dedupe_strategy","dedupe_header","hidden_fields","status": "active"|"paused","paused_at","created_at","updated_at","signing": {"enabled","secret_created_at","old_secret_expires_at"},"verification": {"enabled","provider","secret_created_at","old_secret_expires_at","last_rejected_at","last_rejection_reason"}}`. It never contains the capture token, its hash or a secret.
- `POST /endpoints` `{"name": "1-100 printable chars", "destination_url": "https://…", "max_attempts"?: 1-20, "timeout_seconds"?: 1-30, "dedupe_strategy"?: "none"|"stripe"|"github"|"shopify"|"header", "dedupe_header"?: "<header name>", "hidden_fields"?: ["<name>", …]}` → `201` endpoint object plus `capture_token` (`wgc_…`) and `capture_url` (`{PUBLIC_BASE_URL}/webhooks/in/{token}`). These two appear only here and on rotation. Omitted settings use `DEFAULT_RETRY_LIMIT` / `DEFAULT_DELIVERY_TIMEOUT`. At most 100 endpoints per user (`409 ENDPOINT_LIMIT_REACHED`). The destination must be `https` on port 443 or 8443 (otherwise `422`; ADR-026). It is stored normalised (lowercase scheme and host, no final dot).
- `GET /endpoints` → `200` list, newest first. `GET /endpoints/{id}` → `200` endpoint object.
- `PATCH /endpoints/{id}` → `200` endpoint object. Body: any non-empty subset of `name`, `destination_url`, `max_attempts`, `timeout_seconds`, `dedupe_strategy` (+ `dedupe_header`, only together with `dedupe_strategy`; switching away from `header` clears it), `hidden_fields` (replaces the whole list; `[]` empties it); empty bodies, `null` and unknown fields → `422 VALIDATION_ERROR`. If nothing changes after normalisation, `updated_at` stays the same and no audit record is written. Editing a paused endpoint keeps it paused. With an API key, a request that would change `destination_url` gets `403 SESSION_REQUIRED` and changes nothing; repeating the current URL is allowed (ADR-033).
- `POST /endpoints/{id}/pause`, `/resume` → `200` endpoint object; idempotent.
- `POST /endpoints/{id}/rotate-token` → `200` endpoint object plus a new `capture_token` and `capture_url`; the old token stops working immediately. Not idempotent: each call issues a new token. Session only (ADR-035).
- `POST /endpoints/{id}/signing-secret`, body optional: `{"expire_old_now": false}` → `201` `{"signing_secret": "whsec_…", "signing": {…}}` (T042, ADR-034). Creates the secret, and so turns signing on, or replaces it. The secret appears only here. Session only.
  - A replaced secret keeps signing for 24 hours (`old_secret_expires_at`), next to the new one. A further rotation in that time gets `409 ROTATION_IN_PROGRESS`.
  - `"expire_old_now": true` ends all older secrets at once: use it if one has leaked.
- `DELETE /endpoints/{id}/signing-secret` → `200` `data: null`. Turns signing off at once; idempotent. Session only.
- `PUT /endpoints/{id}/signature-verification` `{"provider": "stripe"|"github"|"shopify", "secret": "…", "expire_old_now": false}` → `200` with the `verification` object (T041, ADR-036). From then on, only captures with a valid signature of that provider are accepted (see Public ingestion). Session only.
  - `secret` is the one the provider shows for this webhook: 16–255 printable ASCII characters, without spaces at the start or end. For Stripe it starts with `whsec_`. It is never shown again.
  - A replaced secret is accepted for 24 hours more (`old_secret_expires_at`). Another replacement in that time gets `409 ROTATION_IN_PROGRESS`. `"expire_old_now": true` ends all older secrets at once, and so does changing the provider.
  - Sending the current provider and secret again changes nothing.
  - `last_rejected_at` and `last_rejection_reason` (`missing`, `invalid` or `expired`) show a recent rejection. They are updated at most once a minute and start empty with each new secret. If they keep changing after you entered a secret, it is probably the wrong one.
- `DELETE /endpoints/{id}/signature-verification` → `200` `data: null`. Stops checking at once: every capture is accepted again. Idempotent. Session only.
- `DELETE /endpoints/{id}` → `200` `data: null`. Soft delete: the capture token stops working, the endpoint disappears from all reads, and its history is kept. A second delete returns `404`.
- Unknown, deleted, or another user's endpoint → `404 ENDPOINT_NOT_FOUND` for every operation.
- Every change is recorded in the audit log (ADR-019).

### API key contract (implemented, T011, ADR-016)
- Key management requires a dashboard session; a request authenticated by an API key gets `403 SESSION_REQUIRED`.
- `POST /api-keys` `{"name": "1-100 chars", "expires_in_days": 1-365 | null}` → `201` `{"id","name","key_prefix","created_at","expires_at","last_used_at","key"}`. `key` (`wgk_…`) is returned only here. At most 25 unrevoked keys per user, otherwise `409 API_KEY_LIMIT_REACHED`.
- `GET /api-keys` → `200` list of unrevoked keys (active and expired), newest first, without `key`.
- `DELETE /api-keys/{key_id}` → `200` `data: null`. Unknown, already-revoked, or another user's key → `404 API_KEY_NOT_FOUND`.
- Use a key as `Authorization: Bearer wgk_…`. Header-authenticated requests skip the `Origin` check. Sending a session cookie together with `Authorization` → `400 AMBIGUOUS_CREDENTIALS`. Invalid, revoked, or expired keys, or keys of inactive users → `401 NOT_AUTHENTICATED`.
- `/api-keys` responses send `Cache-Control: no-store`.

### Session auth contract (implemented, T010)
- `POST /auth/register` `{"email","password"}` → `201` `{"id","email","created_at"}`; no cookie is set. Email is trimmed and lowercased; password 12–128 characters after NFKC normalization. Unknown fields → `422`.
- `POST /auth/login` `{"email","password"}`, optional `"end_other_sessions"` (default `false`) → `200` user object and `Set-Cookie: <name>=<token>; HttpOnly; SameSite=Lax; Path=/; Max-Age=<absolute lifetime>` (+ `Secure`, name `__Host-wg_session` in staging/production; `wg_session` in dev/test). Any session presented with the request is revoked; with `end_other_sessions`, so are all other sessions of the account, in the same transaction (ADR-054).
- `POST /auth/logout` → `200` `data: null`; revokes the presented session server-side and clears the cookie. Idempotent without a session.
- `GET /auth/me` → `200` user object, or `401 NOT_AUTHENTICATED`.
- `GET /auth/sessions` → `200` list, the most recently used first, at most 100: `{"created_at","last_seen_at","current"}` (ADR-054). `last_seen_at` can be a minute old. Session only (`403 SESSION_REQUIRED` for an API key). No limit per account.
- `POST /auth/sessions/end-others` → `200` `{"ended": 2}`. Ends every open session of the account but the one that asks; API keys keep working. No limit per account. Session only. `401` if this session was ended in the meantime; `503 SERVICE_BUSY` after waiting 2 s for other such requests of the account.
- `POST /auth/password` `{"current_password","new_password"}` → `200` `data: null` and a new `Set-Cookie`. Ends all sessions of the account, also the one that asks, which the new cookie replaces; API keys keep working. The new password must differ from the current one (`422`). `403 WRONG_PASSWORD`; `401` if this session was ended in the meantime; `429 RATE_LIMITED` after 5 attempts in 15 minutes, right or wrong; `503 SERVICE_BUSY`. Session only. ADR-055.
- All `/auth/*` responses send `Cache-Control: no-store`.
- Every state-changing `/api/v1` operation authenticated by cookie (or not authenticated) requires `Origin` equal to that of the dashboard (bare serialized origin), or no `Origin` and `Sec-Fetch-Site: same-origin`; otherwise `403 CSRF_CHECK_FAILED`. Enforced by a test over all OpenAPI operations. Requests with an `Authorization` header are exempt (see API keys).

| Code | Status | Meaning |
|---|---|---|
| `INVALID_CREDENTIALS` | 401 | Wrong email or password, unknown or inactive account (indistinguishable) |
| `NOT_AUTHENTICATED` | 401 | Missing, unknown, revoked, idle-expired, or absolute-expired session |
| `AMBIGUOUS_CREDENTIALS` | 400 | Session cookie and `Authorization` header on the same request |
| `CSRF_CHECK_FAILED` | 403 | Cross-site or unverifiable state-changing cookie request |
| `WRONG_PASSWORD` | 403 | The current password given to change it is wrong |
| `SESSION_REQUIRED` | 403 | API key used for key management, to change an endpoint's destination, to issue a new capture token, to create, replace or remove a signing secret, to change the checking of signatures, to list or end sessions, or to change the password |
| `ENDPOINT_NOT_FOUND` | 404 | Unknown, deleted, or another user's endpoint |
| `INVALID_CURSOR` | 422 | The `cursor` is not one this list returned |
| `EVENT_NOT_FOUND` | 404 | Unknown event, or another user's |
| `EVENT_IN_PROGRESS` | 409 | Replay of an event that is still being delivered or waiting for a retry |
| `ENDPOINT_DELETED` | 409 | Replay of an event whose endpoint was deleted |
| `ENDPOINT_LIMIT_REACHED` | 409 | 100 endpoints already exist |
| `INVALID_DESTINATION` | 422 | Destination rejected by the service's save-time validation. HTTP clients normally get `VALIDATION_ERROR` first from the request schema; messages never echo the URL |
| `INVALID_ENDPOINT_SETTINGS` | 422 | Name or delivery settings rejected by the service (HTTP clients normally get `VALIDATION_ERROR` first) |
| `ROTATION_IN_PROGRESS` | 409 | The replaced secret is still valid; wait, or set `expire_old_now` |
| `SIGNING_UNAVAILABLE` | 503 | This server has no `ENCRYPTION_KEYS` (never in staging or production) |
| `SIGNATURE_INVALID` | 401 | Capture without a valid signature, on an endpoint that checks them. Nothing was stored |
| `VERIFICATION_UNAVAILABLE` | 503 | The signature cannot be checked, because `ENCRYPTION_KEYS` or the secret's key is missing. Nothing was stored; `Retry-After: 60` |
| `API_KEY_NOT_FOUND` | 404 | No such unrevoked key for this user |
| `API_KEY_LIMIT_REACHED` | 409 | 25 unrevoked keys already exist |
| `EMAIL_ALREADY_REGISTERED` | 409 | Registration for an existing email |
| `INVALID_EMAIL` | 422 | Email accepted by validation but rejected by the database normalization check |
| `VALIDATION_ERROR` | 422 | Schema validation failed (`details` omit input values) |
| `DAILY_LIMIT_REACHED` | 429 | Captures only: the account's limit for the day is reached; try again after midnight UTC |
| `RATE_LIMITED` | 429 | Too many requests; wait for `Retry-After` seconds (see Rate limits) |
| `SERVICE_BUSY` | 503 | Too many requests at once: no database connection became free in time (`Retry-After: 5`), password-hashing capacity is exhausted, or too many logins, password changes or requests to end sessions for one account (`Retry-After: 1`) |

## Rate limits
Implemented in T044 (ADR-033). Over a limit, requests get `429 RATE_LIMITED` with `Retry-After` in seconds, and nothing is changed.

| Requests | Limit |
|---|---|
| Replays | 60 a minute and 2,000 a day per account |
| `GET /events`, `/events/{id}`, `/events/{id}/attempts`, `/analytics/…`, `/usage` | 300 a minute per account |
| Creating, changing, pausing, resuming, rotating and deleting endpoints and their secrets; creating API keys (revoking them is not limited) | 30 a minute and 300 a day per account |
| Changing the password | 5 in 15 minutes per account, right or wrong |
| Login and changing the password, together | 10 a minute per client address, with short bursts of 10 |
| Registration | 1 a minute per client address, with short bursts of 5 |
| Captures | 20 a second per URL, bursts of 200; 100 a second per client address, bursts of 500 |
| Captures of one account, all endpoints together | 10,000 webhooks and 50 MB a day (UTC), unless the operator has set others |
| Everything else | 50 a second per client address, bursts of 100 |

Sessions and API keys of one account count together.

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| POST | `/endpoints` | Create endpoint |
| GET | `/endpoints` | List owned endpoints |
| GET | `/endpoints/{id}` | Get owned endpoint |
| PATCH | `/endpoints/{id}` | Update configuration |
| DELETE | `/endpoints/{id}` | Soft delete (ADR-018) |
| POST | `/endpoints/{id}/pause` | Pause |
| POST | `/endpoints/{id}/resume` | Resume |
| POST | `/endpoints/{id}/rotate-token` | Issue a new capture token (shown once) |
| POST | `/endpoints/{id}/signing-secret` | Create or replace the signing secret (shown once) |
| DELETE | `/endpoints/{id}/signing-secret` | Turn signing off |
| PUT | `/endpoints/{id}/signature-verification` | Check the provider's signatures, or replace the secret |
| DELETE | `/endpoints/{id}/signature-verification` | Stop checking signatures |

## Events and attempts
| Method | Path | Purpose |
|---|---|---|
| GET | `/events` | Filtered, cursor-paginated event list (implemented, ADR-032) |
| GET | `/events/{id}` | Event detail with redacted request data (implemented, ADR-032) |
| POST | `/events/{id}/replay` | Deliver a finished event again (implemented, ADR-031) |
| POST | `/events/{id}/cancel` | Cancel only work that has not entered an unsafe/in-flight state |
| GET | `/events/{id}/attempts` | Attempt history (implemented, ADR-032) |

Cancel is not implemented.

**`GET /events`** returns the newest events first: `id`, `endpoint_id`, `status`, `generation`, `attempt_count`, `next_attempt_at`, `last_error`, `signature_verified`, `received_at`, `delivered_at`. `signature_verified` is `false` if the endpoint did not check signatures when the event was captured. All parameters are optional; unknown ones get `422`.

| Parameter | Meaning |
|---|---|
| `status` | `pending`, `processing`, `retry_scheduled` (also while the destination host is busy with another delivery; no attempt is used), `delivered`, `dead` or `cancelled` |
| `endpoint_id` | Only this endpoint's events, also after it was deleted |
| `received_from`, `received_to` | ISO 8601 with a time zone; from is included, to is not |
| `limit` | 1 to 100, 50 by default |
| `cursor` | `pagination.next_cursor` of the previous page. Keep the filters the same |

**`GET /events/{id}`** adds `method`, `content_type` and `request`:
```json
{"query_string": "", "headers": [["content-type", "application/json"], ["stripe-signature", "[redacted]"]],
 "body": {"encoding": "utf-8", "content": "{}", "size": 2, "truncated": false}}
```
`content` is the first 64 KiB, as text (`utf-8`) or, if it is not valid UTF-8, as `base64`. `size` is the size of the whole body in bytes.

Secrets are replaced by `[redacted]` in headers, the query string, JSON and form bodies, and the destination's answers, by field name (ADR-038). For example, `{"user":"a","password":"x"}` is shown as `{"user":"a","password":"[redacted]"}`. Names in the endpoint's `hidden_fields` are hidden too (ADR-057): at most 50 names of up to 100 characters. They match whole names, whatever the case and separators (`taxId`, `tax_id`, `Tax-ID`). Paths such as `customer.tax_id` do not work: use `tax_id`. Only the view changes: deliveries and replays send the original.

**`GET /events/{id}/attempts`** returns the attempts of all generations, oldest first, with the same `limit` and `cursor`: `id`, `generation`, `attempt_number`, `status` (`started`, `succeeded`, `failed`, `lost`, `not_sent`), `http_status_code`, `duration_ms`, `error_type`, `started_at`, `completed_at`, and `response` (`headers` and `body_excerpt`, the first 4 KiB).

With an API key, `request` and `response` are always `null`: only a dashboard session sees payloads. Everything in them is untrusted text; escape it when showing it.

**`POST /events/{id}/replay`** takes no body and accepts a session or an API key:
- `202` `{"success": true, "data": {"id": "…", "status": "pending", "generation": 2}}`: queued. Delivery happens later, to the endpoint's current URL; a paused endpoint holds it until it is resumed.
- Works for `delivered` and `dead` events. Earlier attempts are kept.
- Errors: `404 EVENT_NOT_FOUND`, `409 EVENT_IN_PROGRESS`, `409 ENDPOINT_DELETED`.

## Analytics
**`GET /analytics/overview`** (implemented, ADR-052) accepts a session or an API key. `period` is `24h` (default), `7d` or `30d`; anything else gets `422`. It counts the webhooks received in that period by their state now:
```json
{"period": "24h", "received_from": "2026-12-26T10:00:00Z", "received": 12345, "delivered": 9999, "dead": 1,
 "waiting": 2340, "cancelled": 5, "retried": 310, "success_rate": 0.9999, "delivery_time_ms": {"median": 840, "p95": 185000}}
```
- `success_rate` is `delivered / (delivered + dead)`, from 0 to 1, or `null` if there are none.
- `delivery_time_ms` is the time from receipt to successful delivery, retries included, or `null`. Replayed webhooks are left out.
- `waiting` is `pending`, `processing` and `retry_scheduled` together.
- `retried` counts those that needed more than one attempt since their last replay, or wait for the second one. They are in the other counts too.
- Errors: `503 OVERVIEW_BUSY` with `Retry-After` while your figures, or those of several other customers, are being counted; `422 PERIOD_TOO_LARGE` if counting takes over 5 seconds.

**`GET /analytics/report`** (implemented, ADR-053) returns the same figures for each part of the period and for each endpoint. It takes `period` as above and, optionally, `endpoint_id`, which applies to everything in the answer:
```json
{"period": "24h", "received_from": "2026-12-26T10:00:00Z", "bucket_seconds": 3600,
 "buckets": [{"starts_at": "2026-12-26T10:00:00Z", "received": 512, "…": "…"}],
 "endpoints": [{"endpoint_id": "…", "received": 8123, "…": "…"}]}
```
- `buckets` are 24 of an hour (`24h`), 28 of six hours (`7d`) or 30 of a day (`30d`), oldest first, those without webhooks too. They are counted back from the time of the request, not from midnight.
- `endpoints` has those that received something, the busiest first. Deleted ones are included. An `endpoint_id` that is not yours gives an empty report, as in the events list.
- Errors are those of the overview. Only one of the two is counted at a time for each customer.

**`GET /usage`** (ADR-056) returns what the account has used today (UTC), and its limits:
```json
{"day": "2026-12-27", "resets_at": "2026-12-28T00:00:00Z",
 "events": {"used": 8123, "limit": 10000}, "bytes": {"used": 12345678, "limit": 50000000},
 "last_refused_at": null}
```
Accepts a session or an API key. `bytes` counts the body, headers and query string of each stored webhook. Duplicates and refused webhooks do not count. `last_refused_at` is when a webhook was last refused today, to the minute. This happens below the limit too, if a webhook does not fit into what is left.

## Public ingestion
`POST /webhooks/in/{token}` is unauthenticated by user session but authenticated by an unguessable capture token. Support additional HTTP methods only after defining provider requirements; other methods get `405`. Implemented in T020/T023 (ADR-020):
- `202` `{"success": true, "data": {"event_id": "…", "duplicate": false}}`: sent only after the event and its outbox record commit. Any body and content type is accepted, including an empty body.
- `200` `{"success": true, "data": {"event_id": "<original>", "duplicate": true}}`: the endpoint deduplicates and this key was already captured; nothing new is stored (ADR-022).
- `401 SIGNATURE_INVALID`: the endpoint checks signatures, and this one is missing, wrong or too old (Stripe: more than 5 minutes). Nothing is stored. The answer does not say which; the owner sees it in `last_rejection_reason`. Stripe and Shopify send such events again, GitHub does not.
- `503 VERIFICATION_UNAVAILABLE` with `Retry-After: 60`: the signature cannot be checked at the moment. Nothing is stored.
- Order: URL, pause, signature, duplicates. A request without a valid signature never gets `duplicate` or an event ID.
- `404 CAPTURE_NOT_FOUND`: unknown, malformed, rotated or deleted token, or an endpoint whose owner is deactivated. All of these get the same response.
- `503 ENDPOINT_PAUSED` with `Retry-After: 60`: the endpoint is paused.
- `503 ENDPOINT_BUSY` with `Retry-After: 5`: an endpoint change, or a capture that uses the same daily counter, held its lock for over 2 s. Nothing is stored.
- `503 SERVICE_BUSY` with `Retry-After: 5`: no database connection became free within `DB_POOL_TIMEOUT` (10 s). Nothing is stored (T062).
- `413 PAYLOAD_TOO_LARGE` (body > `MAX_REQUEST_SIZE`), `431 HEADERS_TOO_LARGE` (> `MAX_REQUEST_HEADER_COUNT` headers or > `MAX_REQUEST_HEADER_BYTES` in total), `414 QUERY_STRING_TOO_LONG` (> 8 KiB), `400` for a malformed query string, header or body length.
- Stored: method, raw query string, filtered headers, content type, exact body bytes, receipt time. Credentials, hop-by-hop and proxy headers, and the path are not stored.
- Behind Nginx, bodies over `MAX_REQUEST_SIZE` and over-long header lines are rejected at the edge with Nginx's own (non-JSON) responses.
- `429 DAILY_LIMIT_REACHED` with `Retry-After` (seconds until midnight UTC): the customer's daily limit is reached (ADR-056). Nothing is stored. A duplicate of a stored event still gets `200`.
- `429 RATE_LIMITED` with `Retry-After`: too many requests (see Rate limits). The event is **not** stored. Some providers, such as GitHub, do not send it again.

## Delivery requests (what destinations receive)
Implemented in T032 (ADR-028).
- `POST` to the endpoint's destination URL over HTTPS, with the exact captured body. The captured query string is appended to the URL's own.
- Headers: every captured header except credentials (`Authorization`, `Proxy-Authorization`, `Cookie`), connection and proxy headers, plus:
  - `X-WebhookGuard-Event-Id`: the event's ID, the same on every attempt and replay. **Use it to ignore duplicates:** delivery is at-least-once.
  - `X-WebhookGuard-Generation`: 1 for the original delivery, one more for each manual replay (ADR-031). To process replays but ignore other duplicates, compare the event ID and the generation together. If you check signatures, see step 5 below.
  - `X-WebhookGuard-Attempt`: the attempt number, from 1 in each generation.
- An event that WebhookGuard itself delivered is not forwarded again, so endpoints cannot be chained or form loops.
- Answer with any 2xx within the endpoint's `timeout_seconds`. Anything else, redirects included, counts as a failure and is retried up to `max_attempts` times in total.

### Checking the signature
For endpoints with a signing secret (T042, ADR-034), each request also has:
- `X-WebhookGuard-Timestamp`: when this attempt was sent, in Unix seconds.
- `X-WebhookGuard-Signature`: one or more `v1,<base64>` signatures separated by spaces. There are two while a secret is being replaced.

To check a request:
1. Take the exact body bytes, before any JSON parsing.
2. Decode the part of the secret after `whsec_` from base64. That is the key.
3. Compute HMAC-SHA256 over `{event id}.{timestamp}.{body}`, with the values of `X-WebhookGuard-Event-Id` and `X-WebhookGuard-Timestamp`.
4. Accept the request if any `v1` signature matches (compare in constant time) and the timestamp is recent, for example within 5 minutes.
5. Ignore event IDs you have already processed. This also ignores replays from the dashboard. To process those, remember the pairs of event ID and timestamp you have seen for at least the time in step 4, and refuse repeated pairs. Do not rely on `X-WebhookGuard-Generation` for this: it is not signed.

```python
import base64, hashlib, hmac, time

def sent_by_webhookguard(secret: str, headers, body: bytes) -> bool:
    event_id = headers.get("X-WebhookGuard-Event-Id", "")
    timestamp = headers.get("X-WebhookGuard-Timestamp", "")
    signatures = headers.get("X-WebhookGuard-Signature", "").split(" ")
    if not (timestamp.isascii() and timestamp.isdigit()) or len(timestamp) > 12:
        return False
    if abs(time.time() - int(timestamp)) > 300:
        return False
    key = base64.b64decode(secret.removeprefix("whsec_"))
    content = f"{event_id}.{timestamp}.".encode() + body
    expected = b"v1," + base64.b64encode(hmac.new(key, content, hashlib.sha256).digest())
    return any(hmac.compare_digest(expected, s.encode()) for s in signatures)
```

**What a valid signature proves:** WebhookGuard sent the request. It does not prove that your provider did: anyone who has the capture URL can send an event to it, and we sign what we deliver. To close that, let WebhookGuard check the provider's signature (`PUT /endpoints/{id}/signature-verification`), or keep checking it yourself: we forward it unchanged.

The format is that of Standard Webhooks, so its libraries work too: pass them our three headers as `webhook-id`, `webhook-timestamp` and `webhook-signature`.

**Not signed:** the query string and all other headers, `X-WebhookGuard-Generation` and `X-WebhookGuard-Attempt` included. Do not base security decisions on them.

## Response conventions
Success example:
```json
{"success": true, "data": {"id": "uuid", "status": "pending"}}
```
Lists with pages (events, attempts) add the cursor of the next page, `null` on the last one:
```json
{"success": true, "data": [], "pagination": {"next_cursor": null}}
```
Error example:
```json
{"success": false, "error": {"code": "ENDPOINT_NOT_FOUND", "message": "The requested endpoint does not exist."}}
```
Use appropriate HTTP status codes. Do not expose stack traces or internal infrastructure details. Define validation error shape, idempotency behavior, and OpenAPI examples during implementation.
