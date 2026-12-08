# REST API Contract

Base path: `/api/v1`. Authenticated dashboard APIs are separate from public webhook ingestion. All resource operations must enforce tenant ownership server-side.

## Authentication
| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/register` | Create account |
| POST | `/auth/login` | Authenticate |
| POST | `/auth/refresh` | Refresh session |
| POST | `/auth/logout` | Revoke session |
| GET | `/auth/me` | Current user |
| POST | `/api-keys` | Generate key (show plaintext once) |
| GET | `/api-keys` | List keys, never reveal secret |
| DELETE | `/api-keys/{key_id}` | Revoke key |

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| POST | `/endpoints` | Create endpoint |
| GET | `/endpoints` | List owned endpoints |
| GET | `/endpoints/{id}` | Get owned endpoint |
| PATCH | `/endpoints/{id}` | Update configuration |
| DELETE | `/endpoints/{id}` | Delete/disable according to retention policy |
| POST | `/endpoints/{id}/pause` | Pause |
| POST | `/endpoints/{id}/resume` | Resume |

## Events and attempts
| Method | Path | Purpose |
|---|---|---|
| GET | `/events` | Filtered, cursor-paginated event list |
| GET | `/events/{id}` | Event detail with redacted request data |
| POST | `/events/{id}/replay` | Start a new delivery generation |
| POST | `/events/{id}/cancel` | Cancel only work that has not entered an unsafe/in-flight state |
| GET | `/events/{id}/attempts` | Attempt history |
| GET | `/attempts/{attempt_id}` | Attempt detail |

## Analytics
- `GET /analytics/overview`
- `GET /analytics/events`
- `GET /analytics/delivery-success`
- `GET /analytics/latency`

Use database aggregation and bounded date ranges.

## Public ingestion
`POST /webhooks/in/{token}` is unauthenticated by user session but authenticated by an unguessable capture token. Support additional HTTP methods only after defining provider requirements. Enforce request size and rate limits.

## Response conventions
Success example:
```json
{"success": true, "data": {"id": "uuid", "status": "pending"}}
```
Error example:
```json
{"success": false, "error": {"code": "ENDPOINT_NOT_FOUND", "message": "The requested endpoint does not exist."}}
```
Use appropriate HTTP status codes. Do not expose stack traces or internal infrastructure details. Define pagination envelope, validation error shape, idempotency behavior, and OpenAPI examples during implementation.
