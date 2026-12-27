# Load baseline (T062)

What one small server managed on 2026-12-27. These are measurements, not promises: the product has no targets for speed yet (`docs/PRD.md`), and the numbers are there to help choose them.

## Summary
- **Nothing was lost.** Every accepted webhook was stored and queued, no refused one was stored, and every delivery succeeded, in all runs.
- **One API process stores 130 to 200 webhooks a second.** The API process itself seems to be the limit: it used most of a processor, and up to all of it, while the database used 20 to 40% of one. More API processes should help; this was not tried.
- **Beyond that, senders wait.** With 500 or more at once, some wait longer than 10 s for a database connection. They get `503 SERVICE_BUSY` with `Retry-After: 5`, and nothing is stored. Providers that do not send again lose those webhooks.
- **Two worker processes deliver about 25 events a second, eight about 55 to 90**, if destinations answer within 50 ms. Slower destinations lower this in proportion.
- **A backlog of due retries drains at 40 a second at most**, however many workers there are: the sweeper queues at most 200 every 5 seconds.

## Measurements
Run [52036287472](https://github.com/code-azeemahmad/webhookguard/actions/runs/52036287472), commit `01f608c`, on a GitHub runner with 4 processors (AMD EPYC 9V74) and 15 GB of memory. The senders, the whole stack and the destinations shared it.

### Captures
One API process, 30 s per row, bodies of 2 KB, 20 endpoints. Straight to the API, because Nginx limits each address; no deliveries at the same time.

| Senders at once | Stored/s | Median | 95% | 99% | Slowest | Refused (503) | Processor: API / database |
|---|---|---|---|---|---|---|---|
| 100 | 201 | 471 ms | 1297 ms | 1879 ms | 3228 ms | 0 | 89% / 39% |
| 500 | 177 | 2458 ms | 7292 ms | 9510 ms | 10741 ms | 107 | 105% / 35% |
| 1000 | 130 | 6587 ms | 8800 ms | 10151 ms | 11630 ms | 1109 | 74% / 23% |

Times are those of accepted webhooks. Each sender sends the next webhook as soon as the last is answered, so 100 senders are far more than 100 customers. The processor columns are one look in the middle of each run; 100% is one processor.

### Limit in Nginx
Senders behind one address were held to 100 a second plus a burst of 500 (ADR-033): 1,501 accepted in 10 s. The others got `429`, and nothing else went wrong. The test has since been lengthened to 20 s.

### Deliveries
2,000 events of 20 customers, one delivery at a time per customer (`TENANT_DELIVERY_LIMIT=1`). Destinations answer after 50 ms.

| Worker processes | New events | Overdue retries |
|---|---|---|
| 2 (default) | 24.5/s | 24.3/s |
| 8 | 53.9/s | 40.1/s |

## How far to trust the numbers
- They vary between runs and runners. In two earlier runs, eight workers delivered 54 and 88 new events a second. Compare several runs before calling a change faster or slower.
- Captures and deliveries were measured apart. Together they compete for the same computer.
- Not measured: several API processes, large bodies, signature checks, large tables, hours of traffic, and slow or failing destinations. Crashes are covered by `backend/tests/integration/test_failure_injection.py`, without load.

## Running it again
- On GitHub: Actions, "Load test", "Run workflow". The report is in the summary of the run. It also runs on pull requests that change `tests/load/`.
- Here: `make load` (about 8 minutes; Docker and 4 GB of free memory). `QUICK=1 make load` only shows that the test works.

It uses a Compose stack of its own with random secrets, and removes it afterwards. The stack's outbound network has no way to the internet. A lost webhook, a failed delivery, or any answer other than `202` and `503` to a capture fails the run; speed never does.
