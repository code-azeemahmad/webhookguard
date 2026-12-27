# UI / UX Design Specification

## Product experience
A developer-focused operational dashboard. Prioritize fast diagnosis of event state, delivery attempts, retry timing, and actionable errors over decorative charts.

## Information architecture
- Public: login, registration.
- Authenticated shell: overview, endpoints, events, analytics, API keys, settings.
- Endpoint detail: capture URL, destination configuration, retry settings, pause/resume, recent events.
- Event detail: metadata, redacted inbound headers/body, status, next retry, attempt timeline, replay action.

## Key screens
### Overview
Show total events, delivered, failed/dead, pending, success rate, delivery time (median and 95th percentile), for the last 24 hours, 7 days or 30 days, and the latest five events whatever the period. Formulas: ADR-052.

### Endpoint list/detail
Create/edit endpoint; copy capture URL; configure destination, timeout, retry limit, optional signature settings; pause/resume/delete. Avoid accidentally exposing secret material.

### Events
Server-side cursor pagination. Filters: status, endpoint, date range, event ID. Columns: event ID, endpoint, received time, status, attempts, next retry, last error.

### Event detail
Show request metadata and redacted headers/body, current state, generation, and chronological attempt timeline. Show bounded response excerpts and classified errors. Replay requires clear confirmation and preserves history.

### Analytics
Events over time, success/failure, latency, retry frequency, dead-letter volume. Aggregate on backend. Implemented in T056 (ADR-053): four charts, a comparison of endpoints, and all values as a table.

## UI system
- Next.js + React + TypeScript.
- Tailwind CSS and shadcn/ui components.
- TanStack Query for server state.
- React Hook Form + Zod for forms.
- Own SVG charts for analytics (ADR-053). Chart colours are the `chart-*` tokens; check new ones for colour blindness.

## UX and accessibility
- Responsive layouts; usable at desktop and tablet widths.
- Keyboard-accessible navigation, dialogs, filters, and actions.
- Explicit loading, empty, error, and stale-data states.
- Use semantic labels and accessible contrast.
- Display timestamps with timezone context.
- Status must use text/icon as well as color.
- Destructive actions require confirmation.
- Never expose raw secrets in tables, logs, or copied diagnostics.

Visual tokens, brand palette, typography, and detailed component variants are intentionally TBD; do not invent a final brand identity without approval.
