"""The built-in streaming-services catalogue (services.yaml); db/services.py refreshes the services nobody edited.

Contract 8.3. The first start seeds an empty table from the catalogue; every start refreshes the name, aliases, titles
and bundle members of catalogue services whose row is not marked edited (user_edited = 0). Price, renewal, notes,
billing period and active state belong to the user and are never touched; services are never added here.
"""

from importlib import resources
from typing import Any, List, NamedTuple

import yaml
from pydantic import ValidationError

from penguwatch.models import ServiceConfig

REFRESHED_FIELDS = ("name", "aliases", "titles", "includes")
CATALOG_FILE = "services.yaml"


class CatalogError(ValueError):
    """The packaged catalogue is broken (a build bug; tests pin it)."""


class AnimeDefault(NamedTuple):
    """Where an anime goes when no service's aliases match its network (`anime_default:` in services.yaml)."""
    service_id: str
    network: str


def _load_data() -> Any:
    text = resources.files("penguwatch.catalog").joinpath(CATALOG_FILE).read_text(encoding="utf-8")
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as err:
        raise CatalogError(f"{CATALOG_FILE}: not valid YAML ({err.__class__.__name__})") from None


def anime_default() -> AnimeDefault:
    """The catalogue's default anime service and the network name to show with it."""
    data = _load_data()
    block = data.get("anime_default") if isinstance(data, dict) else None
    if not isinstance(block, dict) or not block.get("service") or not block.get("network"):
        raise CatalogError(f"{CATALOG_FILE}: the top level needs an `anime_default:` with `service` and `network`")
    if block["service"] not in {s.id for s in load_catalog()}:
        raise CatalogError(f"{CATALOG_FILE}: anime_default names a service that is not in the catalogue")
    return AnimeDefault(str(block["service"]), str(block["network"]))


def load_catalog() -> List[ServiceConfig]:
    data = _load_data()
    rows = data.get("services") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise CatalogError(f"{CATALOG_FILE}: the top level needs a non-empty `services:` list")
    out: List[ServiceConfig] = []
    for n, row in enumerate(rows, 1):
        try:
            out.append(ServiceConfig(**row))
        except (ValidationError, TypeError) as err:
            raise CatalogError(f"{CATALOG_FILE}: service {n} is invalid ({err.__class__.__name__})") from None
    ids = [s.id for s in out]
    if len(set(ids)) != len(ids):
        raise CatalogError(f"{CATALOG_FILE}: duplicate service ids")
    return out
