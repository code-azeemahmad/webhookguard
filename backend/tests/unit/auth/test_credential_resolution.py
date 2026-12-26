"""Credential rules that must hold before any database work (no DB configured here)."""

import httpx

COOKIE = "wg_session"


async def test_cookie_and_authorization_together_are_rejected_without_database(
    client: httpx.AsyncClient,
) -> None:
    client.cookies.set(COOKIE, "some-session")

    response = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer x"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMBIGUOUS_CREDENTIALS"


async def test_repeated_authorization_headers_are_rejected(client: httpx.AsyncClient) -> None:
    response = await client.get(
        "/api/v1/auth/me",
        headers=[("Authorization", "Bearer wgk_a"), ("Authorization", "Bearer wgk_b")],
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMBIGUOUS_CREDENTIALS"
