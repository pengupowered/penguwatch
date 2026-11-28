"""Shared fixtures: a fully wired AppContainer installed on the real FastAPI app."""

import pytest

from penguwatch.api.deps import AppContainer, install
from penguwatch.config import AppConfig, ServiceConfig
from penguwatch.db.repository import DatabaseRepository
from penguwatch.main import app, security_config
from penguwatch.security import reset_rate_limits
from penguwatch.optimizer.engine import SubscriptionOptimizer
from penguwatch.drivers.simkl.client import SimklClient
from tests.simkl_helpers import APPLE_TV, simkl_drivers, simkl_engine

@pytest.fixture(autouse=True)
def _fresh_throttles():
    """Every test starts with no failed sign-ins and no rate-limit counts: the guards count wrong tokens per client
    address (homeguard's AuthThrottle, 5 a minute), and every test client has the same address, so without this the
    wrong tokens of earlier tests would get later ones a 429."""
    reset_rate_limits()
    yield
    reset_rate_limits()


@pytest.fixture
async def container(tmp_path):
    db_file = str(tmp_path / "test_api.db")
    config = AppConfig()
    config.database.db_path = db_file
    config.services = [
        ServiceConfig(id="apple_tv", name="Apple TV+", monthly_cost=9.99, is_active=True, aliases=["Apple"]),
        ServiceConfig(id="netflix", name="Netflix", monthly_cost=15.49, is_active=False),
    ]

    repo = DatabaseRepository(db_file)
    await repo.initialize(config.services)

    client = SimklClient(client_id="mock_id", access_token="mock_token")
    sync_svc = simkl_engine(client, repo)
    optimizer = SubscriptionOptimizer(repository=repo, config=config.optimizer)

    c = AppContainer(
        config=config, repository=repo, drivers=simkl_drivers(sync_svc), sync=sync_svc,
        optimizer=optimizer, security=security_config, notifier=None,
    )
    install(app, c)

    yield c

    await repo.close()
    if hasattr(app.state, "container"):
        del app.state.container


@pytest.fixture
async def make_repo(tmp_path):
    """Factory for an initialized repository in the test's folder (`make_repo("x.db", [services], key_providers=...)`),
    closed at teardown. Every repository a test file needs is built here, so a new constructor argument is one edit."""
    made = []

    async def build(name="test.db", services=(), **kw):
        repo = DatabaseRepository(str(tmp_path / name), **kw)
        made.append(repo)
        await repo.initialize(None if services is None else list(services))
        return repo

    yield build
    for repo in reversed(made):
        await repo.close()


@pytest.fixture
async def repo(make_repo):
    """An empty initialized repository (no services); files that need seeded data define their own `repo` on make_repo."""
    return await make_repo()


@pytest.fixture
async def make_sync_env(make_repo):
    """Factory for the SIMKL sync setup most sync tests use: (repo, client, sync). `retry0` zeroes the client's retry
    delay (tests that mock 429/5xx answers); `review_mode` stores the review-mode setting when given. The client is
    closed at teardown, before the repository."""
    clients = []

    async def build(name="sync.db", services=(APPLE_TV,), *, retry0=True, review_mode=None, key_providers=None,
                    options=None):
        kw = {} if key_providers is None else {"key_providers": key_providers}
        repo = await make_repo(name, services, **kw)
        client = SimklClient(client_id="cid", access_token="tok")
        clients.append(client)
        if retry0:
            client.retry_base_delay = 0
        sync = simkl_engine(client, repo, options)
        if review_mode is not None:
            await repo.set_state("sync_review_mode", review_mode)
        return repo, client, sync

    yield build
    for client in clients:
        await client.aclose()
