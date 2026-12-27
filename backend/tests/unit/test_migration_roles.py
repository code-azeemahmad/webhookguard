import pytest

from migrations.roles import ROLE_GRANTS, configured_roles

ALL = {setting: f"wg_{n}" for n, setting in enumerate(ROLE_GRANTS)}


@pytest.mark.parametrize("app_env", ["staging", "production", " Production "])
@pytest.mark.parametrize("missing", list(ROLE_GRANTS))
def test_deployed_environments_need_every_role(app_env: str, missing: str) -> None:
    # Without its restriction a process has too many rights, or none at all, and nothing says so.
    environ = {**ALL, "APP_ENV": app_env, missing: " "}

    with pytest.raises(RuntimeError, match=missing):
        configured_roles(environ)


def test_an_unknown_environment_is_refused() -> None:
    with pytest.raises(RuntimeError, match="APP_ENV"):
        configured_roles({**ALL, "APP_ENV": "prod"})


def test_every_role_is_returned_in_a_deployed_environment() -> None:
    assert configured_roles({**ALL, "APP_ENV": "production"}) == ALL


@pytest.mark.parametrize("app_env", [{}, {"APP_ENV": ""}, {"APP_ENV": "dev"}, {"APP_ENV": "test"}])
def test_roles_are_optional_elsewhere(app_env: dict[str, str]) -> None:
    assert configured_roles({**app_env, "MIGRATION_APP_ROLE": "app"}) == {
        "MIGRATION_APP_ROLE": "app"
    }
