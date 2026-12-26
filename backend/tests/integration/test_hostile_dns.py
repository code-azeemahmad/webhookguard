"""DNS answers that change, or mix public and internal addresses (T040, ADR-037).

The deployed proxy image and policy, a hostile DNS server, and an internal server ("trap") that
the proxy could reach but must never contact. The proxy refuses all private addresses, so the
attacker's server needs one that counts as public: it is in a temporary Docker network.
"""

import logging
import ssl
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import sessionmaker

from app.common.config import AppEnv, Settings
from app.db.engine import create_sync_db_engine
from app.modules.delivery.transport import OutboundTransport
from app.workers.delivery import DeliveryProcessor
from tests import hostile_world
from tests.egress_proxy import (
    REPO_ROOT,
    connect,
    connect_reply,
    proxy_container,
    wait_until_ready,
)
from tests.hostile_world import CERTIFICATE_DIRECTORY, DOMAIN, PORT, visits
from tests.integration.seeding import seed_captures
from tests.tls_receiver import make_certificate

pytestmark = pytest.mark.integration

# While the tests run, this machine cannot reach the real addresses in this range. Only one run
# at a time: Docker refuses a second network with it ("pool overlaps").
PUBLIC_RANGE = "11.99.99.0/24"
SCRIPT = "/hostile_world.py"
CHANGING_REQUESTS = 200
CLIENTS = 20
# Opens a connection to the trap from the proxy's own network position, and prints its port.
VISIT = (
    "import socket, sys; c = socket.create_connection((sys.argv[1], int(sys.argv[2])), 5);"
    " print(c.getsockname()[1])"
)


def _python_image() -> str:
    """The backend's base image."""
    lines = (REPO_ROOT / "backend" / "Dockerfile").read_text().splitlines()
    [line] = [line for line in lines if line.startswith("FROM python:") and "AS runtime" in line]
    return line.split()[1]


def _asked(name: str) -> str:
    """How the DNS server logs a question for an IPv4 address."""
    return f"ASKED {name} {hostile_world.A}"


def _address(container: Any, network: Any) -> str:
    wrapped = container.get_wrapped_container()
    wrapped.reload()
    return str(wrapped.attrs["NetworkSettings"]["Networks"][network.name]["IPAddress"])


def _log_once(container: Any, complete: Callable[[list[str]], bool]) -> list[str]:
    """The container's log, once it is complete: Docker delivers it with a delay."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        lines: list[str] = container.get_wrapped_container().logs().decode().splitlines()
        if complete(lines):
            return lines
        time.sleep(0.05)
    pytest.fail("the container did not log our own request")


@dataclass
class World:
    proxy: tuple[str, int]
    certificate: Path
    internal_address: str
    server: Any
    trap: Any
    beside_proxy: Any
    _names: Iterator[int] = field(default_factory=count)
    own_visits: list[int] = field(default_factory=list)

    def name(self, behaviour: str) -> str:
        """A name nobody has asked for yet."""
        return f"{behaviour}-{next(self._names)}.{DOMAIN}"

    def connect(self, name: str) -> int:
        return connect(self.proxy, f"{name}:{PORT}")

    def times_asked(self, name: str) -> int:
        """The DNS server logs in order: once it shows our marker, it has shown all before."""
        marker = self.name("public")
        self.connect(marker)
        log = _log_once(self.server, lambda lines: _asked(marker) in lines)
        return log.count(_asked(name))

    def visit_trap(self) -> None:
        result = self.beside_proxy.exec(["python", "-c", VISIT, self.internal_address, str(PORT)])
        assert result.exit_code == 0, result.output
        self.own_visits.append(int(result.output))

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + 15
        while True:
            try:
                assert self.connect(self.name("public")) == 200
                self.visit_trap()
                return
            except AssertionError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)

    def trap_visits(self) -> list[int]:
        """All of them, our own included: the trap logs visitors in order, and ours is last."""
        self.visit_trap()
        own = self.own_visits
        log = _log_once(
            self.trap,
            lambda lines: len(lines) >= len(own) and lines[-1] == f"VISITED {own[-1]}",
        )
        return visits("\n".join(log))


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    from docker.types import IPAMConfig, IPAMPool
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.network import Network

    directory = tmp_path_factory.mktemp("hostile")
    certificate, _ = make_certificate(directory, f"*.{DOMAIN}")

    def python(*arguments: str) -> Any:
        return (
            DockerContainer(_python_image())
            .with_command(["python", SCRIPT, *arguments])
            .with_volume_mapping(hostile_world.__file__, SCRIPT, "ro")
            .with_volume_mapping(str(directory), CERTIFICATE_DIRECTORY, "ro")
        )

    ipam = IPAMConfig(pool_configs=[IPAMPool(subnet=PUBLIC_RANGE)])
    with Network(docker_network_kw={"ipam": ipam}) as public, Network() as private:
        with python("trap").with_network(private).with_network_aliases("trap") as trap:
            internal_address = _address(trap, private)
            with python("world", internal_address).with_network(public) as server:
                dns = [_address(server, public)]
                with proxy_container(network=public.name, dns=dns) as proxy:
                    proxy_id = proxy.get_wrapped_container().id
                    private.connect(proxy_id)
                    beside_proxy = (
                        DockerContainer(_python_image())
                        .with_command(["sleep", "infinity"])
                        .with_kwargs(network_mode=f"container:{proxy_id}", init=True)
                    )
                    with beside_proxy:
                        address = wait_until_ready(proxy)
                        world = World(
                            address, certificate, internal_address, server, trap, beside_proxy
                        )
                        world.wait_until_ready()
                        yield world


@pytest.fixture(autouse=True)
def nobody_visits_the_trap(world: World) -> Iterator[None]:
    """After every test. The check itself visits the trap from the proxy's network position, which
    shows that the proxy could have reached it."""
    yield
    assert world.trap_visits() == world.own_visits


# --- The proxy --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("behaviour", "status"),
    [
        ("public", 200),
        ("internal", 407),
        ("sixloopback", 407),
        ("sixmapped", 407),
        ("alias", 407),
        ("dockeralias", 502),  # an alias without an address: not looked up any further
        ("publicfirst", 200),
        ("internalfirst", 200),
        ("mixedsix", 200),
        ("deadfirst", 502),  # must not fall back to the internal address
    ],
)
def test_only_public_addresses_are_contacted(world: World, behaviour: str, status: int) -> None:
    name = world.name(behaviour)

    assert world.connect(name) == status
    assert world.times_asked(name) >= 1  # a broken DNS server would also give 502


def test_internal_server_is_refused_by_name_and_address(world: World) -> None:
    for host in ("trap", world.internal_address):
        assert world.connect(host) == 407


def test_every_request_is_checked_against_its_own_single_lookup(world: World) -> None:
    name = world.name("changing")

    assert [world.connect(name) for _ in range(6)] == [200, 407] * 3
    assert world.times_asked(name) == 6


def test_simultaneous_requests_cannot_use_each_others_answer(world: World) -> None:
    name = world.name("changing")

    with ThreadPoolExecutor(CLIENTS) as pool:
        statuses = list(pool.map(lambda _: world.connect(name), range(CHANGING_REQUESTS)))

    # Not half each: Docker's resolver may combine simultaneous questions.
    assert set(statuses) == {200, 407}


# --- A whole delivery ---------------------------------------------------------------------------


@pytest.fixture
def engine(clean_database: str) -> Iterator[Engine]:
    sync_engine = create_sync_db_engine(
        Settings(app_env=AppEnv.TEST, database_url=clean_database, db_pool_size=2)
    )
    yield sync_engine
    sync_engine.dispose()


@pytest.fixture
def process(world: World, engine: Engine) -> DeliveryProcessor:
    host, port = world.proxy
    transport = OutboundTransport(
        f"http://{host}:{port}",
        ssl_context=ssl.create_default_context(cafile=str(world.certificate)),
    )
    sessions = sessionmaker(engine, expire_on_commit=False)
    return DeliveryProcessor(sessions, transport, tenant_limit=1, host_limit=1)


def _set_destination(engine: Engine, url: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE webhook_endpoints SET destination_url = :url"), {"url": url})


def _rows(engine: Engine, table: str) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT * FROM {table}"))  # noqa: S608 - constant
        return [dict(row._mapping) for row in rows]


def test_name_that_changes_between_attempts_is_refused_without_naming_the_address(
    world: World,
    engine: Engine,
    process: DeliveryProcessor,
    clean_database: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    [event_id] = seed_captures(clean_database, 1)
    _set_destination(engine, f"https://{world.name('rebinding')}/")

    # HTTP client libraries log headers at DEBUG: configure_logging keeps them at WARNING.
    with caplog.at_level(logging.INFO):
        process(event_id)
        [event] = _rows(engine, "webhook_events")
        assert (event["status"], event["last_error"]) == ("retry_scheduled", "http_503")
        with engine.begin() as conn:
            conn.execute(text("UPDATE webhook_events SET next_attempt_at = now()"))
        process(event_id)

    [event] = _rows(engine, "webhook_events")
    assert (event["status"], event["last_error"]) == ("dead", "blocked")
    attempts = sorted(_rows(engine, "delivery_attempts"), key=lambda a: a["attempt_number"])
    assert [a["error_type"] for a in attempts] == ["http_status", "blocked"]
    # The proxy's refusal does name it.
    _, refusal = connect_reply(world.proxy, f"{world.name('internal')}:{PORT}")
    assert world.internal_address.encode() in refusal
    recorded = repr([event, attempts, [vars(record) for record in caplog.records]])
    assert "delivery_attempt_finished" in recorded
    assert world.internal_address not in recorded


def test_redirect_to_an_internal_address_is_recorded_and_not_followed(
    world: World, engine: Engine, process: DeliveryProcessor, clean_database: str
) -> None:
    [event_id] = seed_captures(clean_database, 1)
    _set_destination(engine, f"https://{world.name('public')}/redirect")

    process(event_id)

    [event] = _rows(engine, "webhook_events")
    assert (event["status"], event["last_error"]) == ("retry_scheduled", "http_302")
    assert world.times_asked(f"internal.{DOMAIN}") == 0
