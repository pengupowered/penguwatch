"""The running SIMKL driver: the client with the stored login, and one object per capability.

- SimklLibrary (library_sync): the device-PIN login and its renewal, SIMKL's two-phase delta pull
  (https://api.simkl.org/guides/sync: GET /sync/activities, compared with the stored snapshot, then only the buckets
  that moved, with ?date_from=), and pushes of neutral operations (payloads.py).
- SimklCatalog (catalog): search, details, episode lists, sequels, and resolving a TMDB id.
- SimklSchedule (schedule): the airing lists and the user's calendar.
- SimklDiscovery (discovery): trending lists and "users also watched" / "similar" recommendations.
"""

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, Hashable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from penguwatch import clock, telemetry
from penguwatch.drivers.base import (
    SYNC_TRIGGER, ConnectStep, DriverStatus, Episode, LibraryEntry, PullBatch, PullPlan, RelatedTitle, ScheduledEpisode,
    SyncChange, SyncError, SyncOp, Title, normal_ids, state_key,
)
from penguwatch.drivers.simkl import auth, mapper, payloads
from penguwatch.drivers.sync_options import SyncPacing
from penguwatch.drivers.guard import MB, fmt_limit
from penguwatch.drivers.simkl.client import (
    DEFAULT_TTL, RENEW_MARGIN, REPLY_GROUPS, SEARCH_LIMIT, SETTINGS_PATH, SimklAuthError, SimklClient, SimklError,
    SimklReplyTooLarge, SimklScopeError, extract_simkl_id,
)
from penguwatch.drivers.simkl.mapper import DETAIL_MEDIA, MEDIA_OF, READ_ONLY_MSG, STATUS_BUCKETS, SYNC_TYPE_INFO
from penguwatch.models import MediaType
from penguwatch.textsearch import rank_matches, title_names

logger = logging.getLogger("penguwatch.drivers.simkl")

NAME = "simkl"
KEY_SCOPE = state_key(NAME, "scope")
KEY_CLIENT_ID = state_key(NAME, "client_id")
KEY_ACCESS = state_key(NAME, "access_token")
KEY_REFRESH = state_key(NAME, "refresh_token")
KEY_CURSOR = state_key(NAME, "cursor")
KEY_LAST_ERROR = state_key(NAME, "last_error")
# {call: {"at": ISO time, "limit_bytes": n}} for the calls whose reply was over the limit: not asked again for
# TOO_LARGE_SKIP unless the limit changed or a person pressed Sync now
KEY_TOO_LARGE = state_key(NAME, "too_large")
TOO_LARGE_SKIP = timedelta(hours=24)
SEARCH_KINDS = {"show": "tv", "anime": "anime", "movie": "movie"}
KIND_MEDIA = {"tv": "show", "anime": "anime", "movie": "movie"}


def _within(stamp: Any, span: timedelta) -> bool:
    """Whether the ISO time `stamp` is less than `span` ago (False for anything unreadable)."""
    try:
        then = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return False
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return timedelta(0) <= clock.utc_now() - then < span  # a stamp in the future (a clock that was wrong) is not fresh


def _is_transient(e: Exception) -> bool:
    status = getattr(e, "status_code", 0)
    return status == 0 or status == 429 or status >= 500 or (status == 400 and "rate_limit" in str(e))


def _not_found_items(not_found: Any) -> List[Any]:
    """The items of SIMKL's `not_found` answer ({"shows": [...], "movies": [...], ...}, or a plain list)."""
    if isinstance(not_found, dict):
        return [item for v in not_found.values() if isinstance(v, list) for item in v]
    return list(not_found) if isinstance(not_found, list) else []


def _simkl_ids(not_found: Any) -> List[Any]:
    """The SIMKL ids among the items SIMKL did not find (never their titles)."""
    ids = []
    for item in _not_found_items(not_found):
        sid = (item.get("ids") or {}).get("simkl") if isinstance(item, dict) else None
        if isinstance(sid, int) or (isinstance(sid, str) and sid.isdigit()):
            ids.append(int(sid))
    return ids


def _auth_message(e: SimklAuthError) -> str:
    why = "expired" if "expired" in e.message else "was revoked or is invalid"
    return f"Your SIMKL login {why}. Click 'Reconnect SIMKL' to log in again."


class SimklService:
    """One SIMKL account: the client and the capability objects that share it."""

    name = NAME
    label = "SIMKL"

    def __init__(self, client: SimklClient, repository, options):
        self.client = client
        self.repository = repository
        self.options = options
        # live: read from the options object at every call (the settings manager updates it in place)
        if client is not None:  # (a few tests build the service around no client)
            client.reply_limit = lambda group: getattr(options, REPLY_GROUPS[group][0]) * MB
        self.user_cache: Tuple[Any, Any] = (None, None)
        self.library = SimklLibrary(self)
        self.catalog = SimklCatalog(self)
        self.schedule = SimklSchedule(self)
        self.discovery = SimklDiscovery(self)

    @classmethod
    async def create(cls, repository, options, *, app_version: str, on_request=None) -> "SimklService":
        """The client with the stored login (else the configured one) and the callbacks that keep a renewal stored."""
        client_id = await repository.get_state(KEY_CLIENT_ID) or options.client_id
        access_token = await repository.get_state(KEY_ACCESS) or options.access_token
        client = SimklClient(client_id=client_id, access_token=access_token, app_name=options.app_name,
                             app_version=app_version)
        client.set_tokens(access_token, await repository.get_state(KEY_REFRESH), await auth.load_expiry(repository))

        async def persist(access: str, refresh: Optional[str], expires_at: Optional[float]):
            await auth.persist_tokens(repository, access, refresh, expires_at)

        async def rejected(expires_at: Optional[float], still_current=None):
            await auth.mark_renewal_failed(repository, expires_at, still_current)

        client.on_token_refreshed = persist
        client.on_auth_rejected = rejected
        client.on_request = on_request
        return cls(client, repository, options)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def ensure_credentials(self) -> None:
        """Picks up an app id or token stored after the start (the login steps write them)."""
        client, repo = self.client, self.repository
        if not client.client_id:
            cid = await repo.get_state(KEY_CLIENT_ID)
            if cid:
                client.client_id = cid
        if not client.access_token:
            tok = await repo.get_state(KEY_ACCESS)
            if tok:
                client.access_token = tok

    async def _call(self, coro):
        """Runs a SIMKL call of a pull, turning the login errors into SyncError."""
        try:
            return await coro
        except SimklScopeError as e:
            raise SyncError("scope", READ_ONLY_MSG) from e
        except SimklAuthError as e:
            raise SyncError("auth", _auth_message(e)) from e


class SimklLibrary(SyncPacing):
    """library_sync: the account's watchlist, history and ratings."""

    name = NAME
    label = "SIMKL"
    key_provider = NAME
    remote = True

    def __init__(self, service: SimklService):
        self.service = service
        self.apply_sync_options(service.options)

    @property
    def client(self) -> SimklClient:
        return self.service.client

    @property
    def repository(self):
        return self.service.repository

    @property
    def sync_options(self):
        """The live options object: the pace is read from it on every use."""
        return self.service.options

    # --- login ----------------------------------------------------------------------------------------------------

    def is_connected(self) -> bool:
        return bool(self.client.access_token)

    async def needs_reconnect(self) -> bool:
        """The stored state says a reconnect is needed AND the login cannot renew itself: the refresh token was
        refused, or there never was one (a pasted token)."""
        if await self.repository.get_state(auth.KEY_STATE) != auth.NEEDS_RECONNECT:
            return False
        return not (self.client.refresh_token and not self.client.refresh_rejected)

    async def maintain(self) -> Optional[str]:
        return await self.client.renew_if_due()

    async def on_auth_error(self, error: SyncError) -> str:
        return await auth.record_auth_failure(self.repository, self.client, error.message)

    async def confirmed(self) -> None:
        await auth.token_works(self.repository, self.client)

    async def status(self) -> DriverStatus:
        await self.service.ensure_credentials()
        client, repo = self.client, self.repository
        login = await auth.describe(repo, client, RENEW_MARGIN)
        user_info = None
        if client.access_token:
            user_info, self.service.user_cache = await auth.cached_user_info(self.service.user_cache, client)
        scope = await repo.get_state(KEY_SCOPE)
        details = {
            **login,
            "scope": scope,
            "can_write": None if scope is None else ("media:write" in scope),
            "client_id_configured": bool(client.client_id),
            "user": user_info.get("user") if isinstance(user_info, dict) else None,
            "account": user_info.get("account") if isinstance(user_info, dict) else None,
        }
        return DriverStatus(driver=NAME, connected=bool(client.access_token), auth_state=login["auth_state"],
                            configured=bool(client.client_id), message=login["auth_message"], details=details)

    async def local_status(self) -> DriverStatus:
        """status() from what is stored and in memory only: no call to SIMKL (no account details), so no token is
        renewed or written. For readers that must not touch the account (the MCP sync_status tool)."""
        await self.service.ensure_credentials()
        client = self.client
        login = await auth.describe(self.repository, client, RENEW_MARGIN)
        return DriverStatus(driver=NAME, connected=bool(client.access_token), auth_state=login["auth_state"],
                            configured=bool(client.client_id), message=login["auth_message"], details={})

    async def connect(self, step: Optional[Mapping[str, Any]] = None) -> ConnectStep:
        """No step: starts the device login (a code to enter at simkl.com/pin). With the state of that step: checks
        whether it was approved, and stores the login when it was."""
        await self.service.ensure_credentials()
        client, repo = self.client, self.repository
        if step is None:
            try:
                data = await client.get_pin()
            except Exception as e:
                return ConnectStep(kind="error", message=f"Failed to get PIN: {e}")
            return ConnectStep(
                kind="code", code=data.get("user_code"),
                url=next((u for u in (safe_login_url(data.get(k)) for k in
                                      ("verification_uri_complete", "verification_uri", "verification_url")) if u), None),
                interval=data.get("interval"), expires_in=data.get("expires_in"),
                state={k: data.get(k) for k in ("user_code", "device_code", "auth_type") if data.get(k) is not None})
        try:
            data = await client.poll_pin_token(user_code=step.get("user_code"), device_code=step.get("device_code"))
        except Exception as e:
            return ConnectStep(kind="error", message=f"Error polling PIN: {e}")
        if data.get("result") == "OK" and data.get("access_token"):
            token = data["access_token"]
            refresh = data.get("refresh_token")
            try:
                ttl = int(data.get("expires_in"))
            except (TypeError, ValueError):
                ttl = 0
            expires_at = time.time() + ttl if ttl > 0 else (time.time() + DEFAULT_TTL if refresh else None)
            async with client.login_change_lock():  # no older save may land after this one
                client.set_tokens(token, refresh, expires_at)
                await auth.persist_tokens(repo, token, refresh, expires_at, new_login=True)
            if data.get("scope"):
                await repo.set_state(KEY_SCOPE, data["scope"])
            else:
                await repo.delete_state(KEY_SCOPE)
            await repo.delete_state(KEY_LAST_ERROR)
            self.service.user_cache = (None, None)
            return ConnectStep(kind="done")
        return ConnectStep(kind="pending", state=dict(step), message=data.get("message"))

    async def set_credentials(self, values: Mapping[str, str]) -> Dict[str, Any]:
        """Stores an app id (client_id) and/or a pasted access token (access_token)."""
        client, repo = self.client, self.repository
        client_id = (values.get("client_id") or "").strip()
        access_token = (values.get("access_token") or "").strip()
        if client_id:
            await repo.set_state(KEY_CLIENT_ID, client_id)
            client.client_id = client_id
        if access_token:
            async with client.login_change_lock():  # no renewal of the previous login may be saved after this
                # A pasted token has no matching refresh token (set_tokens drops the old one: it would overwrite the
                # pasted token on the next renewal)
                client.set_tokens(access_token, None, None)
                await repo.set_state(KEY_ACCESS, access_token)
                await repo.delete_state(KEY_REFRESH)
                await repo.delete_state(auth.KEY_EXPIRES)
                await auth.clear_needs_reconnect(repo)
        return {"client_id_set": bool(client_id), "token_set": bool(access_token)}

    async def disconnect(self) -> None:
        client, repo = self.client, self.repository
        async with client.login_change_lock():  # no renewal of the old login may be saved after the deletes
            client.set_tokens(None, None, None)
            for key in (KEY_ACCESS, KEY_REFRESH, KEY_CURSOR, auth.KEY_EXPIRES, auth.KEY_RENEWED, auth.KEY_STATE,
                        auth.KEY_MSG, auth.KEY_SOFT, KEY_TOO_LARGE):
                await repo.delete_state(key)
        self.service.user_cache = (None, None)

    async def diagnose(self) -> Dict[str, Any]:
        """What SIMKL answers (status and message) to a public and an authenticated call."""
        await self.service.ensure_credentials()
        c = self.client
        return {
            "client_id_set": bool(c.client_id),
            "client_id_preview": (c.client_id[:6] + "…") if c.client_id else None,
            "token_set": bool(c.access_token),
            "public_search": await c.probe("/search/tv", params={"q": "severance", "limit": 1}),
            "activities": await c.probe("/sync/activities"),
        }

    # --- pull -----------------------------------------------------------------------------------------------------

    def decode_entry(self, media_type: str, native: Any) -> Optional[LibraryEntry]:
        return mapper.parse_entry(native, media_type=MediaType(media_type)) if isinstance(native, dict) else None

    def _change(self, item: Dict[str, Any], media_type: MediaType) -> Optional[SyncChange]:
        sid = extract_simkl_id(mapper.item_obj(item))
        if not sid:
            return None  # nothing to stage or apply
        return SyncChange(kind="entry", media_type=media_type.value, ids={NAME: sid},
                          entry=mapper.parse_entry(item, media_type=media_type), native=item)

    # --- replies over the limit -------------------------------------------------------------------------------------

    async def _remembered(self, call: str, group: str, what: str, make_call):
        """`await make_call()` (a client call), unless this call's reply was over its limit within the last 24 hours
        under the same limit: then the same SimklReplyTooLarge is raised at once, without asking SIMKL again. A person's
        Sync now always asks again. A reply over the limit is remembered; one that fits forgets the call."""
        repo, client = self.repository, self.client
        try:
            known = json.loads(await repo.get_state(KEY_TOO_LARGE) or "{}")
        except ValueError:
            known = {}
        entry = known.get(call) if isinstance(known, dict) else None
        if isinstance(known, dict) and isinstance(entry, dict) and SYNC_TRIGGER.get() not in ("manual", "login"):
            fresh = _within(entry.get("at"), TOO_LARGE_SKIP)
            if fresh and entry.get("limit_bytes") == client.reply_limit(group):
                error = SimklReplyTooLarge(group, entry["limit_bytes"], what)
                telemetry.reply_too_large(error)  # a restart forgets the System tab's list: it is filled again from here
                raise error
        try:
            result = await make_call()
        except SimklReplyTooLarge as e:
            known = known if isinstance(known, dict) else {}
            known[call] = {"at": clock.utc_now().isoformat(), "limit_bytes": e.limit_bytes}
            await repo.set_state(KEY_TOO_LARGE, json.dumps(known))
            raise
        if isinstance(known, dict) and call in known:
            del known[call]
            if known:
                await repo.set_state(KEY_TOO_LARGE, json.dumps(known))
            else:
                await repo.delete_state(KEY_TOO_LARGE)
        return result

    async def _forget(self, prefix: str) -> None:
        """Drops the remembered refusals of the calls whose name starts with `prefix`."""
        try:
            known = json.loads(await self.repository.get_state(KEY_TOO_LARGE) or "{}")
        except ValueError:
            return
        if isinstance(known, dict) and any(k.startswith(prefix) for k in known):
            known = {k: v for k, v in known.items() if not k.startswith(prefix)}
            if known:
                await self.repository.set_state(KEY_TOO_LARGE, json.dumps(known))
            else:
                await self.repository.delete_state(KEY_TOO_LARGE)

    async def _fetch_type(self, media: str, date_from: Optional[str] = None) -> List[Dict[str, Any]]:
        """One media type's list. The whole list first; one status at a time when SIMKL says it has too many items
        (400 max_items) or the reply is over the library limit. A status that is still over the limit raises
        SimklReplyTooLarge: the caller must then treat the type as not read (never as empty)."""
        client = self.client
        delta = " (changes only)" if date_from else ""
        call = f"library:{media}{':delta' if date_from else ''}"

        async def one(status: Optional[str]) -> List[Dict[str, Any]]:
            what = f"library list of {media}" + (f", status {status}" if status else "") + delta
            data = await self._remembered(
                call + (f":{status}" if status else ""), "library", what,
                lambda: self.service._call(client.get_all_items(media, status=status, date_from=date_from,
                                                                extended="full")))
            return data.get(media) or []

        try:
            whole = await one(None)
            await self._forget(f"{call}:")  # the whole list fits again: its statuses are no longer a way round
            for status in STATUS_BUCKETS:
                telemetry.reply_fine(f"SIMKL:library list of {media}, status {status}{delta}")
            return whole
        except SimklError as e:
            if not (isinstance(e, SimklReplyTooLarge) or (e.status_code == 400 and "max_items" in e.message)):
                raise
        # Very large library: fetch one status at a time
        items: List[Dict[str, Any]] = []
        for status in STATUS_BUCKETS:
            if media == "movies" and status in ("watching", "hold"):
                continue
            items.extend(await one(status))
        return items

    async def _remote_ids(self, media: str) -> frozenset:
        data = await self._remembered(
            f"ids:{media}", "library", f"list of the {media} ids",
            lambda: self.service._call(self.client.get_all_items(
                media, extended="simkl_ids_only", episode_watched_at=False, next_watch_info=False)))
        return frozenset(sid for sid in (extract_simkl_id(mapper.item_obj(i)) for i in data.get(media) or []) if sid)

    @staticmethod
    def _too_large_error(failures: List[Tuple[str, SimklReplyTooLarge]]) -> SyncError:
        """The sync error for the parts of the library SIMKL's reply was too large for: which list, the limit, that
        nothing was changed for it, and what to do."""
        parts = []
        for media, e in failures[:3]:
            outcome = {"library": f"the {media} library was not changed", "ratings": f"your {media} ratings were not changed"}[e.group]
            if e.what.startswith("list of the"):
                outcome = f"no {media} titles were removed"
            parts.append(f"SIMKL's {e.what} is over the {fmt_limit(e.limit_bytes)} limit, so {outcome}.")
        if len(failures) > 3:
            parts.append(f"{len(failures) - 3} more lists were too large.")
        labels = list(dict.fromkeys(f"'{e.setting_label}'" for _, e in failures))
        parts.append(f"Raise {' and '.join(labels)} in {SETTINGS_PATH}, then press Sync now.")
        return SyncError("too_large", " ".join(parts))

    @staticmethod
    def _list_moved(cur: Dict[str, Any], old: Dict[str, Any]) -> bool:
        """True if a list/status bucket (or a bare 'all' bump) changed, i.e. the items must be re-fetched."""
        return any(cur.get(b) != old.get(b) for b in STATUS_BUCKETS) or (
            cur.get("all") != old.get("all")
            and all(cur.get(b) == old.get(b) for b in ("rated_at", "removed_from_list", "playback"))
        )

    @staticmethod
    def _pull_plan(force_full: bool, current: Dict[str, Any], saved: Optional[Dict[str, Any]]):
        """("full", [(media, media_type)]), ("delta", [(media, media_type, cur, old)]) or ("none", [])."""
        if saved is None or force_full or not saved.get("all"):
            return "full", [(media, media_type) for media, (_, media_type) in SYNC_TYPE_INFO.items()]
        if current.get("all") == saved.get("all"):
            return "none", []
        changed = []
        for media, (act_key, media_type) in SYNC_TYPE_INFO.items():
            cur = current.get(act_key) or {}
            old = saved.get(act_key) or {}
            if cur != old:
                changed.append((media, media_type, cur, old))
        return "delta", changed

    async def plan_pull(self, cursor: Any, full: bool) -> PullPlan:
        """The cursor is SIMKL's /sync/activities answer as it stood after the last complete pull."""
        current = await self.service._call(self.client.get_activities())
        await auth.token_works(self.repository, self.client)  # an authenticated call just succeeded
        saved = cursor if isinstance(cursor, dict) else None
        mode, plan = self._pull_plan(full, current, saved)
        return PullPlan(mode=mode, cursor=current, detail=plan)

    async def pull(self, plan: PullPlan, cursor: Any) -> AsyncIterator[PullBatch]:
        """The parts of the library, one media type at a time. A type whose reply SIMKL sent too large is not read: it
        yields nothing (no listing, so nothing counts as removed), the other types go on, and at the end a SyncError of
        kind "too_large" names what was left (the engine applies what was read, keeps the cursor and says so)."""
        failures: List[Tuple[str, SimklReplyTooLarge]] = []
        if plan.mode == "full":
            for media, media_type in plan.detail:
                try:
                    items = await self._fetch_type(media)
                except SimklReplyTooLarge as e:
                    failures.append((media, e))
                    continue
                keys = frozenset(sid for sid in (extract_simkl_id(mapper.item_obj(it)) for it in items) if sid)
                yield PullBatch(media_type=media_type.value, changes=self._changes(items, media_type), listing=True,
                                remote_keys=keys)
        elif plan.mode == "delta":
            date_from = cursor["all"]
            for media, media_type, cur, old in plan.detail:
                if self._list_moved(cur, old):
                    try:
                        items = await self._fetch_type(media, date_from=date_from)
                    except SimklReplyTooLarge as e:
                        failures.append((media, e))
                    else:
                        yield PullBatch(media_type=media_type.value, changes=self._changes(items, media_type))
                if cur.get("rated_at") != old.get("rated_at"):
                    try:
                        data = await self._remembered(
                            f"ratings:{media}", "ratings", f"ratings list of {media} (changes only)",
                            lambda: self.service._call(self.client.get_ratings(media, date_from=date_from)))
                    except SimklReplyTooLarge as e:
                        failures.append((media, e))
                    else:
                        yield PullBatch(media_type=media_type.value, changes=[
                            SyncChange(kind="rating", media_type=media_type.value, ids={NAME: sid},
                                       rating=it.get("user_rating"), entry=mapper.parse_entry(it, media_type=media_type),
                                       native=it)
                            for it, sid in ((it, extract_simkl_id(mapper.item_obj(it))) for it in data.get(media) or [])
                            if sid])
                if cur.get("removed_from_list") != old.get("removed_from_list"):
                    try:
                        keys = await self._remote_ids(media)
                    except SimklReplyTooLarge as e:
                        failures.append((media, e))  # no listing: nothing is removed
                    else:
                        yield PullBatch(media_type=media_type.value, listing=True, remote_keys=keys)
        if failures:
            raise self._too_large_error(failures)

    def _changes(self, items: List[Dict[str, Any]], media_type: MediaType) -> List[SyncChange]:
        return [c for c in (self._change(it, media_type) for it in items) if c is not None]

    async def entries(self, media_type: str) -> List[SyncChange]:
        mt = MediaType(media_type)
        return self._changes(await self._fetch_type(MEDIA_OF[media_type]), mt)

    # --- push -----------------------------------------------------------------------------------------------------

    def batch_key(self, op: SyncOp) -> Optional[Hashable]:
        return payloads.batch_key(op)

    async def push(self, ops: Sequence[SyncOp]) -> Any:
        try:
            path, body = payloads.request_for(list(ops))
        except ValueError as e:
            if len(ops) > 1:
                raise SyncError("unbatchable", str(e)) from e
            raise SyncError("rejected", str(e)) from e
        try:
            resp = await self.client.push(path, body)
        except SimklScopeError as e:
            raise SyncError("scope", READ_ONLY_MSG) from e
        except SimklAuthError as e:
            raise SyncError("auth", "SIMKL rejected the access token. Reconnect SIMKL.") from e
        except Exception as e:
            status = getattr(e, "status_code", 0)
            if status == 409:  # duplicate watch event = already recorded
                raise SyncError("duplicate", str(e)) from e
            if _is_transient(e):
                raise SyncError("transient", str(e)) from e
            raise SyncError("rejected", str(e), permanent=status in (400, 404, 422) and "rate_limit" not in str(e)) from e
        if len(ops) > 1:
            # SIMKL always answers with a not_found object, usually with empty lists ({"movies": [], "shows": []}):
            # only items in it mean something was not applied
            not_found = resp.get("not_found") if isinstance(resp, dict) else None
            missing = len(_not_found_items(not_found))
            if missing:
                # SIMKL ids only: the answer can quote titles, which stay out of the log (it is exported to Loki)
                logger.warning(f"SIMKL could not match {missing} of the {len(ops)} titles in a batched {ops[0].kind}; "
                               f"those changes were not applied there (SIMKL ids: {_simkl_ids(not_found)[:20]})")
        return resp


def safe_login_url(value: Any) -> Optional[str]:
    """The device-login page link SIMKL sent, only when it is an https:// address on simkl.com (the page puts it in a
    link the owner clicks and types a login into); None for anything else."""
    if not isinstance(value, str) or len(value) > 500 or not value.isprintable():
        return None
    try:
        parts = urlsplit(value.strip())
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return None
    return value.strip() if host == "simkl.com" or host.endswith(".simkl.com") else None


class SimklCatalog:
    """catalog: SIMKL's catalogue, by SIMKL id."""

    key_provider = NAME

    def __init__(self, service: SimklService):
        self.service = service

    async def ready(self) -> bool:
        await self.service.ensure_credentials()
        return bool(self.service.client.client_id)

    @staticmethod
    def parse_link(text: str) -> Optional[Tuple[str, int, str]]:
        """(NAME, id, media type) for a pasted link to a title on SIMKL; None for anything else."""
        m = re.search(r"simkl\.com/(tv|anime|movies)/(\d{1,12})(?!\d)", text, re.I)
        return (NAME, int(m.group(2)), {"tv": "show", "anime": "anime", "movies": "movie"}[m.group(1).lower()]) if m else None

    async def search(self, query: str, media_types: Sequence[str], limit: int = SEARCH_LIMIT,
                     detailed: int = 8) -> List[Title]:
        """Searches TV, anime and movies (in the order of `media_types`), `limit` results of each, best match first
        (textsearch.rank_matches); the first `detailed` of them get their details."""
        kinds = tuple(dict.fromkeys(SEARCH_KINDS[m] for m in media_types if m in SEARCH_KINDS))

        def order(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            return rank_matches(query, items, names=lambda i: title_names(mapper.search_title(i)),
                                year=lambda i: mapper.search_title(i).year)

        return [mapper.search_title(item) for item in
                await self.service.client.search(query, kinds=kinds or ("tv", "anime", "movie"), limit=limit,
                                                 enrich=detailed, order=order)]

    async def title(self, media_type: Optional[str], ids: Mapping[str, Any]) -> Optional[Title]:
        """Details by SIMKL id; with no media type, each type is tried. None when SIMKL has nothing."""
        sid = ids.get(NAME)
        if not sid:
            return None
        order = [MediaType(media_type)] if media_type else [MediaType.SHOW, MediaType.ANIME, MediaType.MOVIE]
        for mt in order:
            try:
                record = await self.service.client.get_details(DETAIL_MEDIA[mt.value], sid)
            except Exception as e:
                logger.debug(f"Details for SIMKL {sid} failed: {e}")
                record = {}
            if record and (record.get("title") or media_type):
                return mapper.details_title(record, mt)
        return None

    async def episodes(self, media_type: str, ids: Mapping[str, Any]) -> Optional[List[Episode]]:
        media = "anime" if media_type == "anime" else "tv"
        return mapper.parse_episodes(await self.service.client.get_episodes(media, ids[NAME]), media)

    def episode_limit_bytes(self) -> int:
        """The size limit an episode list is read under now (the engine compares it with the one a refusal was under)."""
        return self.service.client.reply_limit("episodes")

    async def related(self, media_type: str, ids: Mapping[str, Any]) -> Optional[List[RelatedTitle]]:
        return mapper.extract_sequels(await self.service.client.get_details("anime", ids[NAME]))  # raising = failed

    async def resolve(self, media_type: str, ids: Mapping[str, Any]) -> Optional[Tuple[Dict[str, Any], str]]:
        """A SIMKL id for a title known by its TMDB id (and whether SIMKL files it as anime)."""
        if ids.get(NAME):
            return dict(ids), media_type
        provider = next((p for p in ("tmdb", "imdb") if ids.get(p)), None)
        if not provider:
            return None
        await self.service.ensure_credentials()
        query = {provider: ids[provider]}
        if provider == "tmdb":  # an IMDb id says movie or show by itself
            query["type"] = "movie" if media_type == "movie" else "show"
        for hit in await self.service.client.lookup_by_id(**query):
            sid = extract_simkl_id(hit) or extract_simkl_id(hit.get("show") or hit.get("movie") or {})
            if sid:
                anime = hit.get("type") == "anime" or bool(hit.get("anime_type"))
                return {**ids, NAME: sid}, ("anime" if anime else media_type)
        return None


class SimklSchedule:
    """schedule: what airs in the next five weeks, from SIMKL's public calendar files (tv and anime): one conditional
    request each (none within the file's max-age, a 304 when it has not changed), and every episode about to air for
    every title SIMKL knows, with its moment. This replaces the airing lists and the account's calendars, which held
    nothing the files lack and cost four requests per run."""

    calendar_driven = True  # its entries cover every airing title: the engine may lengthen the polling of episode lists

    def __init__(self, service: SimklService):
        self.service = service
        self.complete = False  # whether the last upcoming() read both files

    async def upcoming(self) -> List[ScheduledEpisode]:
        client = self.service.client
        entries: List[ScheduledEpisode] = []
        self.complete = True
        for media in ("tv", "anime"):
            try:
                entries.extend(await client.get_calendar_file(
                    media, lambda data, media=media: mapper.calendar_file_entries(data, media)))
            except SimklError as e:
                logger.debug(f"Calendar of {media} failed: {e}")
                self.complete = False
        return entries


class SimklDiscovery:
    """discovery: SIMKL's trending lists and its per-title recommendations."""

    key_provider = NAME

    def __init__(self, service: SimklService):
        self.service = service

    async def ready(self) -> bool:
        await self.service.ensure_credentials()
        return bool(self.service.client.client_id)

    async def trending(self, media_type: str, interval: str) -> List[Title]:
        media = {"show": "tv", "anime": "anime", "movie": "movies"}[media_type]
        raw = await self.service.client.get_trending(media, interval)
        return [t for t in (mapper.catalog_item(r, media_type) for r in raw[:60]) if t]

    async def recommendations(self, media_type: str, ids: Mapping[str, Any]) -> List[Tuple[Title, float]]:
        """"Users also watched" (weight 1.5) and "similar" (1.0), better ranks scoring more."""
        try:
            d = await self.service.client.get_details(DETAIL_MEDIA[media_type], ids[NAME])
        except Exception as e:
            logger.debug(f"SIMKL recommendations for {ids.get(NAME)} failed: {e}")
            return []
        out: List[Tuple[Title, float]] = []
        for weight, key in ((1.5, "users_recommendations"), (1.0, "similar")):
            for rank, r in enumerate(d.get(key) or []):
                kind = str(r.get("type") or "").lower()
                mt = "movie" if kind.startswith("movie") else "anime" if kind == "anime" else "show"
                item = mapper.catalog_item(r, mt)
                if item and item.ids.get(NAME):
                    out.append((item, weight * (1.0 + (12 - min(rank, 12)) / 12.0)))
        return out


__all__ = ["SimklService", "SimklLibrary", "SimklCatalog", "SimklSchedule", "SimklDiscovery", "normal_ids"]
