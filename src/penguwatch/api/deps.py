"""Shared API plumbing: the AppContainer, its request-scoped providers and small request helpers."""

from dataclasses import dataclass, field
from typing import Any
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from penguwatch.background import spawn  # noqa: F401 (the routes' fire-and-forget helper)
from penguwatch.models import Show
from penguwatch.db.repository import DatabaseRepository
from penguwatch.optimizer.engine import SubscriptionOptimizer
from penguwatch.config import AppConfig
from penguwatch.sync.active import ActiveDrivers
from penguwatch.sync.engine import SyncEngine


@dataclass
class AppContainer:
    config: AppConfig
    repository: DatabaseRepository
    drivers: ActiveDrivers
    sync: SyncEngine
    optimizer: SubscriptionOptimizer
    security: Any = None  # SecurityConfig, for the System tab
    notifier: Any = None  # notify.Notifier
    webhooks: Any = None  # webhooks.WebhookDispatcher
    settings: Any = None  # settings.manager.SettingsManager (the settings store; None until the settings component sets it up)
    background: set = field(default_factory=set)


def install(app: FastAPI, container: AppContainer) -> None:
    app.state.container = container


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def get_repo(c: AppContainer = Depends(get_container)) -> DatabaseRepository:
    return c.repository


def get_sync(c: AppContainer = Depends(get_container)) -> SyncEngine:
    return c.sync


def get_drivers(c: AppContainer = Depends(get_container)) -> ActiveDrivers:
    return c.drivers


def get_optimizer(c: AppContainer = Depends(get_container)) -> SubscriptionOptimizer:
    return c.optimizer


def get_config(c: AppContainer = Depends(get_container)) -> AppConfig:
    return c.config


READER_NO_REFRESH = ("The read token reads what is stored; asking the outside services again (refresh) needs the "
                     "access token.")


def owner_refresh(request: Request, refresh: bool = Query(False)) -> bool:
    """A route's `refresh` query flag (ask the outside service now instead of using the stored copy), refused with a
    403 to the read token: it would spend the owner's credentials and shared rate limits. Without the flag the read
    token reads as before."""
    if refresh and (request.scope.get("homeguard") or {}).get("auth") == "reader":
        raise HTTPException(status_code=403, detail=READER_NO_REFRESH)
    return refresh


def unprocessable(loc, message: str) -> HTTPException:
    """A 422 in FastAPI's own shape (`detail` is a list of {type, loc, msg}), for checks the models cannot make."""
    return HTTPException(status_code=422, detail=[{"type": "value_error", "loc": list(loc), "msg": message}])


async def show_or_404(repo: DatabaseRepository, show_id: int) -> Show:
    show = await repo.get_show_by_id(show_id)
    if not show:
        raise HTTPException(status_code=404, detail="Show not found")
    return show


def household_ids(config: AppConfig, ids, loc) -> list:
    """The member ids a request names, checked against the household (each a current member; none twice), in the
    members' order. A 422 names the first unknown one."""
    members = config.household.ids
    for member_id in ids or ():
        if member_id not in members:
            raise unprocessable(loc, f"No household member has the id {member_id!r}")
    return config.household.current(ids or ())
