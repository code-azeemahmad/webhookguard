"""Every state-changing /api/v1 operation must reject cross-site requests (ADR-015).

Behavioural rather than structural: FastAPI's route tree is internal (0.137+), so routes are
discovered from the public OpenAPI schema and each is called with a foreign Origin.
"""

import re

import httpx

from app.modules.auth.csrf import SAFE_METHODS

FOREIGN_ORIGIN = "https://evil.example"
PATH_PARAM = re.compile(r"\{[^}]+\}")
PLACEHOLDER_ID = "00000000-0000-0000-0000-000000000000"


async def test_every_unsafe_api_operation_rejects_cross_site_requests(
    client: httpx.AsyncClient,
) -> None:
    schema = (await client.get("/openapi.json")).json()
    operations = [
        (method.upper(), PATH_PARAM.sub(PLACEHOLDER_ID, path))
        for path, item in schema["paths"].items()
        if path.startswith("/api/v1/")
        for method in item
        if method.upper() not in SAFE_METHODS
    ]
    assert operations, "expected at least one state-changing API operation"

    unprotected = []
    for method, path in operations:
        response = await client.request(method, path, headers={"Origin": FOREIGN_ORIGIN})
        if response.status_code != 403:
            unprotected.append((method, path, response.status_code))

    assert unprotected == []
