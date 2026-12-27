# Proposed Repository Structure

```text
webhookguard/
├── CLAUDE.md
├── README.md
├── .claude/
│   ├── settings.json
│   ├── agents/
│   ├── skills/
│   ├── hooks/
│   ├── plugins/              # optional, only for project-maintained plugin packages
│   └── mcp/                  # optional source/helpers; not MCP config
├── docs/
├── project-management/
├── backend/
│   ├── app/
│   │   ├── api/v1/
│   │   ├── modules/{auth,endpoints,ingestion,events,delivery,retries,analytics}/
│   │   ├── workers/
│   │   ├── security/
│   │   ├── common/
│   │   └── models/
│   ├── migrations/
│   ├── tests/{unit,integration,security,e2e}/
│   ├── Dockerfile
│   └── alembic.ini
├── frontend/
├── infrastructure/{nginx,certbot,egress,backup,postgres,redis,prometheus,grafana}/
├── scripts/
├── tests/
├── docker-compose.yml
├── docker-compose.production.yml
├── .env.example
└── Makefile
```

This is a target layout from the implementation plan, not an assertion that these directories currently exist. Reconcile it with any existing repository before moving files. Keep shared models/contracts deliberate; avoid circular imports across modules.
