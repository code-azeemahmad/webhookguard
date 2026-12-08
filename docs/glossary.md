# Glossary

- **Capture URL:** Public URL containing a high-entropy token used by a provider to submit events.
- **Webhook event:** Persisted inbound request and its metadata.
- **Delivery attempt:** One outbound HTTP execution with a recorded result.
- **Delivery generation:** A logical execution series; replay should create a new generation.
- **Deduplication key:** Stable key used to recognize a repeated provider event within an endpoint.
- **Transactional outbox:** Database record committed atomically with an event and later published to the broker.
- **Sweeper:** Periodic process that finds due or abandoned work and schedules recovery.
- **Lease:** Time-bounded ownership marker for processing work.
- **Dead letter:** Event that exhausted its configured retry policy or reached a permanent terminal condition.
- **At-least-once:** Delivery may be repeated; consumers must be idempotent.
- **SSRF:** Server-side request forgery; attacker causes the service to make requests to unintended network destinations.
