# Technology Stack

| Area | Selected technology | Responsibility / notes |
|---|---|---|
| Backend language | Python | Primary backend language |
| API | FastAPI | REST and public ingestion |
| ORM | SQLAlchemy 2.x | Typed database access |
| Migrations | Alembic | Versioned schema changes |
| Validation | Pydantic v2 | API contracts/configuration |
| Database | PostgreSQL | Authoritative persistent state |
| Egress proxy | Smokescreen | Refuses non-public destinations at connection time (ADR-026) |
| Broker/cache | Redis | Celery broker and distributed rate-limit support |
| Background jobs | Celery + Celery Beat | Delivery tasks and periodic scheduling |
| HTTP client | HTTPX | Outbound webhook requests |
| Backend tests | Pytest | Unit/integration/security tests |
| Quality | Ruff, Mypy | Lint/format and type checking |
| Frontend | Next.js, React, TypeScript, npm | Dashboard (ADR-041), on Cloudflare Workers in production (ADR-059) |
| Styling/components | Tailwind CSS, shadcn/ui | Design system |
| Data fetching | TanStack Query | Server state |
| Forms | React Hook Form + Zod | Form state and validation |
| Charts | Own SVG components (ADR-053) | Analytics visualization |
| Containers | Docker, Docker Compose | Local and initial deployment |
| Reverse proxy | Nginx | TLS termination/routing/body limits |
| CI/CD | GitHub Actions | Quality gates and image build/deploy |
| Metrics | Prometheus | Metrics collection |
| Dashboards | Grafana | Operational visualization |
| Load testing | k6 | Ingestion and worker load testing |

## Dependency policy
- Pin dependencies with a lockfile and update deliberately.
- Avoid adding libraries when the selected stack already covers the need.
- Select production-grade password hashing, cryptographic primitives, and SSRF-safe transport implementations after security review.
- Hosting: Cloudflare for the dashboard, DNS and backups (R2), one AWS EC2 server for the rest (ADR-059). Secrets manager and email provider are not specified yet.
