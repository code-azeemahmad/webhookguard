# Review: PostgreSQL row-level security (T045)

**Status:** proposal by Claude, 2026-12-27. The product owner decides. Nothing is implemented.

**Recommendation:** adopt it, for the API's requests only, before team workspaces (FR-26) are built or outside developers join. It does not have to hold up the first release.

## What it would add
Today three things keep customers apart (ADR-017): every query of a request goes through a repository that adds the owner, a test refuses code that does not, and a harness attacks every operation as another customer. A mistake in the repository itself, or in raw SQL that the test does not recognise, would still show one customer's data to another.

With row-level security, PostgreSQL adds the owner to every query itself. Such a mistake would then return nothing.

It does not help against someone who controls the API process: that process chooses the customer. It also does not replace the tests.

## How it would work
- `ENABLE ROW LEVEL SECURITY` on the tables with a `user_id`. The table owner, who runs migrations, is not affected.
- The API sets the customer at the start of each transaction: `SELECT set_config('app.tenant_id', :id, true)`. The setting ends with the transaction, so a pooled connection cannot carry it into another request.
- Policy for the API's role: `USING (user_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)`. Without a customer, nothing is visible.
- The dispatcher, worker and sweeper have their own database roles (ADR-024, ADR-025, ADR-027) and work for all customers. They get policies of their own that allow every row. Their column rights stay as they are.

## What makes it more than a switch
| Access without a known customer | Proposal |
|---|---|
| Finding a session or an API key by its hash | A `SECURITY DEFINER` function for each that returns only the owner's ID. The API then sets the customer and reads as usual |
| Finding an endpoint by its capture token | The same, then the capture runs as that endpoint's owner |
| Registration and login (`users`) | `users` has no `user_id` and stays without a policy |
| Audit records | They can only be added. The policy also checks the owner of a new record |

Other costs: one more statement per transaction; each query plan has to be checked, since the condition is applied twice; every test that reads tables directly needs a customer or another role; and the migration must be out before the API that relies on it, which takes two releases.

**Effort:** a medium task, larger than T046 and smaller than T032, mostly in the lookups and tests. The capture path is the risky part, because a mistake there refuses webhooks.

## Alternatives
- **Stay as we are.** Reasonable while the code base is small and every query passes the test. This is the choice until the decision is made.
- **One schema or database per customer.** Stronger, but migrations and connections grow with the number of customers. Not worth it here.

## Decision needed
1. Adopt it as described, or stay as we are?
2. If adopted: before the first release, or before team workspaces (recommended)?
