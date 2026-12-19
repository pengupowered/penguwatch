# Changelog

All notable changes to PenguWatch are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.18.2] - 2026-12-19

Nothing changes in the app: this release is the same PenguWatch with faster tests behind it.

### Changed
- **Test tooling only, never part of an install: the browser tests take about a tenth of the time** (14 minutes to 90
  seconds). They run side by side, every theme is checked on one loaded page instead of a reload for each, and what needs
  no browser (which theme a browser shows, the limits on a theme's effect, the rule for "has it aired") is tested in plain
  Node. `scripts/test-ui.sh --quick` runs only those small tests, in seconds. New development dependencies: pytest-xdist
  and execnet.

## [0.18.1] - 2026-12-19

### Security
- **OpenTelemetry 1.45.2 is now the minimum.** `opentelemetry-api` up to 1.45.1 can be made to use excessive CPU time
  by a crafted `traceparent` value (CVE-2026-126360). The 0.18.0 image and install scripts already used 1.45.2, but
  the Python package still accepted 1.45.1, so upgrading an existing install with pip could keep it. PenguWatch reads
  that value only from HTTP headers, which cannot carry the line break the attack needs.
- **Test tooling only, never part of an install:** the browser tests' ESLint is 10.17.0, which brings minimatch 11.0.12
  (CVE-2026-118764), and cross-spawn 7.1.2 and ws 8.23.2 fix advisories published since 0.18.0 (GHSA-ghv9-86vm-4v8m,
  GHSA-m6qr-m48x-3xhh, GHSA-w3gc-668g-rf8f, GHSA-37g9-w4hg-h9qr).

## [0.18.0] - 2026-11-28

### Added
- **How aggressive the sync is.** Settings > Sync > **How aggressive** (`simkl.sync_pace`): Gentle, Normal or Fast
  sets the pause between requests, how many titles a round refreshes and how old stored details and episode lists may
  get. Normal is exactly what PenguWatch did (0.5 s, 25 titles, the usual ages) and the default; Gentle is 1 s, 10
  titles, twice as old; Fast is 0.2 s, 60 titles, half as old. Under Advanced, four numbers win over the choice, one
  by one (`call_pause_seconds`, `details_per_pass`, `episode_lists_per_pass`, `refresh_age_percent`; empty takes the
  choice's). Requests stay one at a time. See [Sync](docs/sync.md#how-aggressive).
- **The calendar files.** The schedule reads SIMKL's public calendar files (tv and anime: every episode about to air in
  five weeks, with its moment) instead of the airing lists and your account's calendars. A file is kept: it is not asked
  for again within its `max-age`, and then the request carries `If-None-Match` / `If-Modified-Since`, so an unchanged
  file costs a `304`. The trending files do the same. The calendar flags a title whose episode list lacks an episode or
  has one on another day, and that list is fetched at the next round.
- **A title's initials find it.** "SNL" now finds Saturday Night Live, "HIMYM" How I Met Your Mother. In the Add title
  search the order is: the exact title (earliest year first), then the titles whose initials are the query (the ones
  already in your library first, then the most voted), then the titles that start with it, then the rest. Before, the
  real "Saturday Night Live" came 18th behind its spin-offs. In the Library search (and the `search_library` tool) a
  query equal to a title's initials matches it; "sn" does not match "snl" (whole initials only). Initials are the
  first character of each word after the usual folding of case, accents and punctuation; digits count ("2 Broke
  Girls" is "2bg"), "&" is no word, articles count ("The Office" is "to"); every name of the title counts (English and
  alternative titles); queries of one character are not compared with initials. The stored search text of every title
  is recomputed once (database migration 0023).
- **The phone's bottom bar is a setting.** Settings > Display > **Phone tab bar** (`display.phone_tabs`) picks the tabs
  on the bar, one to four, in the order you give them; More is always last and lists the rest. The default is what the
  bar was (Up Next, Optimizer, Library), so nothing changes until you change it. Applies when a page is next loaded.
  The `"bar"` field of a tab's `panel.json` is gone (it is ignored if present).
- **Library: "Hide not out yet".** A switch next to "Ready to binge" leaves out the titles that are not out; it is
  remembered in the browser. While it is on, a status chip that hides something shows "46 of 64" (shown of total), and a
  list whose titles are all not out says so. `GET /api/shows` takes `released=true|false` (only titles that are out, or
  only those not out; absent: all), applied in SQL with the same rule as `is_released`; the `up_next` and `search_library`
  MCP tools take `released_only`.
- **The System tab's Memory tile shows the container's memory against its cap**: "93 MB of 1.5 GB", a bar that turns
  amber from 75 % and red from 90 %, and the peak. It reads the container's cgroup (usage is `memory.current` minus the
  inactive file cache, as `podman stats` shows); outside a container it shows the process's resident memory and "no
  cap". `GET /api/system` gains `memory` (`used_bytes`, `limit_bytes`, `peak_bytes`, `source`); `rss_bytes` stays.
  New metrics: `penguwatch_container_memory_used_bytes` and `penguwatch_container_memory_limit_bytes` on `/metrics`, and
  `penguwatch.container.memory.used` / `.limit` in OpenTelemetry (no limit sample without a cap).
- **The compose files cap the container's memory at 1.5 GB** (`mem_limit` and `memswap_limit`, changeable with
  `PENGUWATCH_MEMORY_LIMIT` in `.env`). podman-compose 1.0.6 ignores `memswap_limit` (see Operations).
- **MCP tool calls are exported through OpenTelemetry** as `penguwatch.mcp.calls` (Prometheus:
  `penguwatch_mcp_calls_total{tool,outcome}`), next to the other metrics; `/metrics` already had the same counter.
- Migration 0022: `episodes.air_at` (the UTC moment an episode airs, `null` while only a day is known), `episodes.air_src`
  (`schedule` when SIMKL's calendar set the time) and `shows.next_episode_air_at`. Nothing is guessed: the moments fill
  in as each episode list is fetched again (within a day for titles you are watching).
- API and tools: shows carry `next_episode_air_at` and episodes `air_at` (UTC, `2026-11-26T15:26:00Z`); the `up_next`,
  `schedule` and `title` tools give `air_at` in your time zone ([API](docs/api.md), [MCP](docs/mcp.md)).
- **"Not out yet" badge** on Library cards, the details dialog, Up Next and Discover: "Out 1 Oct 2027" when the release
  date is known, else "Not out yet". The ratings of a title that is not out stay on its card, in italics with a dashed
  outline.
- Migration 0021: `shows.released_on` (the title's first release, from the catalogue: a movie's release date, a series'
  first air date, TVmaze's premiere), `shows.imdb_rating_source` (`imdb`, `mal` or `simkl`) and `shows.simkl_votes` (kept,
  not shown yet), and an index so the "has an episode aired" test is one lookup. Existing titles get their release date
  at the next enrichment pass: titles that are not out and Plan to Watch first, a title the catalogue has no date for is
  asked again after a day (a week when it looks released).
- API and tools: every title carries `is_released` and `released_on` (and `imdb_rating_source`); the `title`,
  `search_library`, `tonights_pick` and `up_next` tools say `is_released` (and `released_on` when known, `imdb_source`
  when `imdb` is a stand-in); Discover items carry `released_on` and, when the date is known, `is_released`. Catalogue
  drivers fill `Title.released_on`, and a `RatingReading.source` names whose score a stand-in is
  ([Drivers](docs/drivers.md)).
- **Reply-size limits** for SIMKL and TVmaze (Settings, Advanced; six settings, all live): a reply is read as a stream
  and dropped as soon as it is over the limit of its kind of call (library lists 128 MB, ratings 128 MB, episode lists 64
  MB, discovery 32 MB, anything else 16 MB; counted after decompression). A library list over the limit is fetched one
  status at a time; a status that is still too large fails the sync of that media type only, with the list, the limit,
  "the library was not changed" and what to do, and removes nothing. A refused call is not repeated for 24 hours unless
  its limit changed or you press Sync now. An episode list keeps the stored one and says so in the details dialog; the
  System tab has a **Replies over the limit** card; `GET /api/shows/{id}/episodes` has `list_too_large`
  ([Configuration](docs/configuration.md), [API](docs/api.md)).
- A warning, in the log at start-up and on the System and Settings tabs, when the access token is shorter than 20
  characters (`short_token` in `GET /api/system`'s `security`, `short_token` in `GET /api/settings`).
- **A read token for AI assistants and scripts that only read** (`PENGUWATCH_READ_TOKEN`, optional, 32+ random
  characters). With it a client reads the API (`GET`/`HEAD` under `/api/`), `/metrics` and `/openapi.json` and calls
  `POST /mcp`; every change, the backup and CSV downloads, the calendar feed and signing out everywhere are refused
  (`403`), and so are the reads that ask SIMKL with your login or spend shared rate limits (Discover, the catalogue
  search, a driver's diagnosis, an episode list's `refresh=true`). It never gets the calendar key (`calendar_feed` in
  `GET /api/system` is `null` for it). It is never slowed down by others' wrong guesses. [MCP](docs/mcp.md) now tells you to give the assistant
  this token instead of the access token. A shorter one, or one equal to the access token, is ignored with an error.
  `GET /api/system`'s `security` gains `read_token` (one is in force) and `view_without_token` (always false).
- **An optional session secret** (`PENGUWATCH_SESSION_SECRET`, 16+ random characters: `openssl rand -hex 32`) signs
  the sign-in cookies and the calendar key instead of the token, so a copied cookie is no offline check of the token,
  and the right calendar key is accepted while the address's calendar keys are throttled. Recommended when calendar
  apps subscribe to a PenguWatch under rootless Podman. Off by default (nothing is generated); setting it signs every
  browser out once and changes the calendar URL once ([Security](docs/security.md#access-token)).

### Changed
- **The Library loads its list a page at a time.** The page asks for 60 titles, then the next 60 as you scroll, instead
  of the whole filtered list on every change of status, sort, filter or search (94 KB for a 2,900-title Completed list
  becomes 4 KB for the first page). The cards, their order, the counts and the scrolling are the same. New on the API:
  `GET /api/shows` takes `limit` and `offset` (the reply then has the list's size in `X-Total-Count`) and
  `ready_to_binge`; `GET /api/shows/counts` gives titles per status (and how many are not out) for the chips. Without
  the new parameters `GET /api/shows` is unchanged.
- **The page asks for less at load.** The Optimizer plan and the tidy count (the header's "unused" figure and the
  Library's Tidy button) are fetched after the first screen is in, and the calendar's feed address when the Schedule
  tab is first opened, so a load makes 9 requests before the first screen is complete instead of 12.
- **`GET /` is revalidated.** The page carries an `ETag` and `Cache-Control: private, no-cache`, so a reload with
  nothing changed is a `304` with no body; a release or a changed setting changes the page and it is sent again.
- **Fewer requests to SIMKL for the same data** (a 30-day simulation on a copy of a library of 819 titles, nothing changing in it: 255 requests a day
  became 106, 48 of them the 30-minute check for changes, which is unchanged): a completed anime's sequels come with its details (the separate sequels pass,
  a second request every 7 days, is gone: `sequel_checks` in a sync's result stays, as 0); details of a title that has
  ended are read every 30 days, of a movie every 90, of the rest every 14 (a completed anime too: its sequels);
  the episode list of an ended Plan to Watch or On Hold title is read every 30 days instead of every 3 (opening the
  title still refreshes it); a list of a show you watch is read every 3 days instead of every 20 hours while the
  calendar covers it; a title whose details never give a network (a movie) is no longer asked again each time it
  changes; each title's refresh age is stretched by up to 20 % by an amount of its own, so a library imported in one day
  is not refreshed in one day again.
- **Sync now answers after the pull.** The refresh of details and episode lists that followed a sync ran inside the
  sync lock, so Sync now (and the next sync) waited for it. It now has a lock of its own and runs in the background
  after Sync now (the answer says `"upkeep": "background"`); a scheduled sync still waits for it, as before. One refresh
  runs at a time and one more may wait.
- **An episode is out at the minute it airs, not at midnight.** Each episode keeps the exact moment it airs (SIMKL's
  and TVmaze's times), and one rule decides "has it aired" everywhere (counts, Up Next, the details checklist, the
  library's "out" rule, Tonight's Pick, the Air Schedule, the tools): the moment when it is known, else the day in your
  time zone. For an upcoming episode PenguWatch prefers SIMKL's calendar, which has the time SIMKL's site shows as
  "airing next" (the episode list can be a few minutes off); it moves the stored time only for an episode that has not
  aired and whose stored day is within two days of the calendar's, and a later fetch of the episode list does not undo it.
  A small task wakes at the air time and recounts the titles that came due from the stored lists (no network), so the
  counts are right within seconds, not at the next sync.
- **Screens.** Up Next says "Caught up. Next episode airs today 10:26 AM" (or "tomorrow 10:26 AM", "Thu 27 Nov, 10:26
  AM"; without a time "today", "tomorrow", "Thu 27 Nov") and the "Aired today" chip counts only episodes whose time has
  passed. The details dialog shows the time of the next new episode and of the upcoming ones. The Air Schedule shows each
  entry's time and orders entries by time within a day, entries without a time last. Times are shown in your
  time zone (`server.timezone`), in your browser's time format. The calendar feed has a timed event (as long as the
  title's runtime, 30 minutes when unknown) when the time is known and an all-day event otherwise; event ids are
  unchanged. "Premieres" badges and the morning notification stay date-only.
- **Titles that are not out yet come last.** A title's ratings before its release come from a handful of early voters
  (a 10 from three votes), so they no longer top the rating sorts. In every rating sort (`imdb`, `simkl`,
  `rating:<source>`, including your own sources) the titles that are out come first and the ones that are not come
  after them, each group in the order it had; the default Priority sort puts the titles that are out first within a
  priority; the Likely-interest sort puts the titles that are not out last. Your own rating, title, next-air and
  recently-watched sorts are unchanged. Tonight's Pick (the tab, `POST /api/decide/pick` and the `tonights_pick` tool)
  never picks a title that is not out.
- **"Out" is one rule** (`penguwatch.release`, used by the sorts, the pick, the cards and the tools): when the title's
  release date is known, it is out on that day; without one it is out when it has an episode that has aired, or aired
  episodes and a year that is this year or earlier; otherwise it is not out. "Today" is the day in your time zone.
- **A movie, or a series the catalogue only gave a total for, no longer claims aired episodes it does not have.** A movie
  is aired once it is out; details set "aired = total" only for a title with a sign it aired (its release date, an
  episode date or a year before this one), and an unannounced title that showed aired episodes nobody watched gets 0
  at its next refresh. This is why unannounced anime movies showed 1/1 aired.
- **An anime's IMDb badge says what it is.** Where the IMDb column holds the MyAnimeList (or the catalogue's own) score
  because the title has no IMDb rating, the badge reads "MAL" (or "SIMKL") with a tooltip saying so, and so does the
  Likely-interest reason.
- **A change no longer makes the next screen re-read the whole library.** PenguWatch keeps the parsed library between
  requests; any change (marking an episode, a rating, the background refresh of one title's details) used to throw all
  of it away, and the next Library, Up Next, Tidy or Optimizer request read every title again: about 0.5 s at 5,000
  titles, during which the app answered nothing else. Now a change re-reads only the titles it touched (the database
  itself records which), so the Library after a click answers in about the time it takes when nothing changed (5,000
  titles: 560 ms became about 30 ms, and the app no longer stalls up to 0.4 s meanwhile; a library of 820 titles: 120 ms
  became about 10 ms). A change of the household's members, a failed write or a write touching more than half the
  library (a first import) still re-reads everything. The background refresh writes each title once instead of three
  times and picks its titles without reading the whole library. The Optimizer plan, the Tidy suggestions, the header's
  figures and the rating sources' counts are computed once until something changes (and at most a minute for the
  figures that move with the clock), a ratings import no longer rebuilds its title index each time, Up Next reads the
  next episodes in one query, and the daily housekeeping refreshes the database's query statistics.

### Security
- **One long address can no longer freeze the app.** The log's credential masking took time that grew with the square
  of a long path (a 64,000-character address held every request for about 45 seconds). The masking is linear now and
  never reads more than 16,384 characters (of a longer text the first and the last 8 KB, so a long traceback keeps its
  last line, the cause), the request log line cuts the path at 200 characters, and control characters
  in a path (`%0A`) are written as `\x0a`, so a request cannot forge a log line.
- **The digest sender reads none of the receiver's answer.** It streams the reply and keeps only the status, under one
  deadline for the whole exchange, and asks for no compression: a receiver could answer a digest or a "Send test" with
  a few KB of stacked gzip that inflated to gigabytes.
- **Every SIMKL and TVmaze exchange has one deadline** (three times the client's timeout, plus 2 s per MB the call may
  read), so a server that drips one byte at a time cannot hold the sync. It counts as a network error.
- **Stored markup from SIMKL in the Tidy dialog.** A sequel's year is a number or nothing when it is read, when Tidy
  builds its list, and when the dialog draws it.
- **Poster and banner links** from SIMKL and TVmaze are kept only when they are https addresses on the hosts those
  services serve images from (simkl.in, tvmaze.com); another link is dropped and the card shows no poster.
- **The SIMKL sign-in page link** is offered only when it is an https address on simkl.com (the driver checks, and the
  page refuses anything that is not https).
- **Ids that go into a URL path.** A title id sent to the API is a number or letters, digits, `_` and `-` only (a 422
  otherwise), and the SIMKL driver turns its id into a whole number before it builds a path.
- **The data folder is made private (0700) at start**, also in the container, whose image creates it 0755.
- **Input limits.** The library search takes at most 200 characters and the catalogue query 1,000 (a pasted share
  link with its tracking parameters), `member` and `min_rating`
  are capped, `days_ahead` is 0 to 100000, pasted links with absurd numbers are not ids; each answers 422 instead of a
  500. The settings import is parsed off the event loop. The TVmaze summary cleaner is linear and reads at most 50,000
  characters.
- **Frontend:** the System, Settings, Review, Discover and loading placeholders escape what they print (no change to
  what the pages show), and patterns that checked a whole value now use a full match and ASCII digits.
- **SIMKL and TVmaze redirects stay on the host.** The clients followed any redirect and a redirect to another host would
  have carried the app id header there. They now follow only a redirect to the same host (https, at most three in a row);
  any other is an error that names the target host and sends nothing to it.
- **`aiosqlite` is pinned at WARNING**, like `httpx` and `httpcore`: at the debug log level it logged every SQL statement
  with its parameters, including the stored SIMKL tokens.
- **Every wrong credential is throttled now, not only the sign-in page.** A wrong Bearer token or a wrong token on the
  sign-in page counts: after 5 within a minute from one address, that address's tokens and sign-ins get `429` (with
  `Retry-After`) for up to a minute without being checked; after 20 a minute from all addresses together, so does
  every address that has not signed in within a day. Wrong calendar keys are counted the same way in a throttle of
  their own, which stops only calendar keys ("Too many wrong link keys ..."). Before, Bearer tokens and calendar keys
  could be guessed at full speed. Signed-in browsers and the read token are never refused; the right calendar key is
  accepted while its address's calendar keys are throttled only with a session secret (without one the key is
  derived from the token, so it waits out the minute like a wrong one). **Noticeable under rootless Podman**, where
  every client has one address: while a device sends wrong tokens, scripts and Prometheus using the access token get
  `429` too (give them the read token); while a page loads the calendar URL with a wrong key, the calendar apps do
  (set a session secret). The 429 says "Too many failed sign-in attempts ...".
- **Another site can no longer drive the sign-in throttle.** `POST /login` now gets the same Origin check as every
  change: a sign-in form posted from another site gets `403` and is not counted. A page that loads the calendar URL
  with a wrong key (an `<img>`: a GET needs no Origin check) counts only against calendar keys, so it cannot lock you
  out of signing in or stop your scripts either. A sign-in behind a reverse proxy with another public name needs that
  name in `PENGUWATCH_ALLOWED_ORIGINS`, as changes already did.
- **The text log format masks credentials in tracebacks too**, as the JSON format and the exported spans did: an
  exception whose text named a URL with `client_id=` or an `Authorization: Bearer` header was written in clear after
  the masked message.
- **The SIMKL device login's code** comes back from the page and goes into a request path: it is used only when it is
  letters, digits and dashes (at most 16).
- **HSTS with `PENGUWATCH_COOKIE_SECURE=1`:** every answer then carries `Strict-Transport-Security: max-age=31536000`.
- **The cross-origin and websocket refusal log lines cut the path to 200 characters and escape control characters**:
  a `%0A` in a path could write a forged second log line, and a 64 KB path filled the log.
- The guards' failure counters and rate-limit buckets keep a bounded number of addresses (they never forgot one).
- The guards (homeguard) are re-vendored from 29c8d68 (was 82f1127). Existing sign-ins and the subscribed calendar URL
  keep working. `PENGUWATCH_VIEW_WITHOUT_TOKEN`, which the new guards read, is not offered and is ignored with a
  warning.

### Fixed
- **A search that changes nothing no longer redraws the Library.** The search box re-fetched the list 300 ms after any
  input event, even when the text was already applied, which closed a card's status or Who editor opened in that moment.
  It now fetches only when the text differs.
- **A change shows up in the answer to it, also while the page is loading lists.** A read that ran while another
  read was between its two steps could see the database as it was before a change that had already been saved, so
  the answer to an edit (or the next read) sometimes showed the old value (about 5 reads in 100 under load). The
  guards' database layer (homeguard 29c8d68) now runs each read statement in one step.
- **One odd id from SIMKL or TVmaze no longer fails a whole sync.** An id of digits in another script (`²`), or of
  thousands of digits, made reading it raise, and the pull of its whole list failed. Such an id is now left out (as is
  a number too large to store); the title and the rest of the list are read.
- **A date-time stored in an episode's air date counts by its day everywhere.** An episode whose `air_date` held a date-time and
  that had no air moment was cut to its day in some places and not in others, so one title could be out in the checklist
  and not out under "Hide not out yet". One rule (`penguwatch.release`) now serves every list, count and filter.
- **"Keep mine" now also keeps your watched count.** Declining an incoming change where only the number of watched
  episodes differs (one side has no per-episode detail) queued nothing, so the account kept its count and never offered
  it again; it now clears the title's watch history on the account and sends PenguWatch's episodes again, watched
  specials included (or, from a count, the first N of the title's list). It takes episodes off the account (a clear,
  or unwatching some) only when PenguWatch can name every episode it counts, numbered as the account numbers them (the
  first N of the account's own list, or episodes of a title whose list comes from the account's own catalogue: not,
  say, an anime's TVmaze list). Otherwise nothing is taken away: when the account has fewer, only the episodes PenguWatch can
  name are added; when it has more, it keeps its count. The review says so before you choose. The episodes, list
  status and rating sent after a clear are never dropped after failed tries like other refused changes: they stay in
  the outbox, retrying, so the account's history is never left cleared without a word. A removed title that you keep
  is re-added with its watched episodes, list status and rating (in that order), not only its list.
- **Unwatching on an old episode list is no longer undone.** When a title's stored list was more than 12 hours old, a
  click used it and fetched it again in the background; when that fetch finished it could mark the first episodes
  watched again from the count the title had before the click (and "Keep mine" would then send them). A fetched list
  now seeds watched episodes from the count only for a title's first list, and from the count the title has when the
  list arrives.
- **A real IMDb score of an anime is no longer replaced by a sync.** A SIMKL library entry that has only MyAnimeList's
  or SIMKL's score for an anime replaced the stored IMDb score (votes and all) with it, labelled MAL or SIMKL. A sync
  now treats that score as a stand-in, as the catalogue refresh does: it fills an empty IMDb column (labelled) or
  follows an earlier stand-in, and never replaces a real IMDb score (named `imdb`, or with votes).
- **The library is no longer kept stale after a cancelled request.** A request cancelled while it read the library (a
  closed tab, a timeout) could leave a read open on the library's own database connection; the next read then saw the
  data from before the latest change and kept that title as it was until it was written again. Each read on that
  connection is now one step.
- **Paging through the library cannot skip or repeat a title** that ties with another on every sort column (two titles
  of the same name, say) when a sync changes the list between pages: every sort now ends with the title's id.
- **The docs no longer say the container's memory cap means no swap.** podman-compose 1.0.6 ignores `memswap_limit`, so
  the container may also use as much swap as its 1.5 GB cap; docs/security.md and the compose files' comments now say
  so (docs/operations.md already did). The cap is unchanged.
- **An anime's score that is really MAL's or SIMKL's now says so.** Anime stored before the "MAL 6.1" label existed (or
  whose details gave neither an IMDb nor a MAL score) kept an unlabelled number in the IMDb column that showed as
  "IMDb": it was never renamed, and a stand-in whose score had moved was never replaced. An anime's score with no
  recorded source and no votes (a real IMDb score always has votes) is now named at the next enrichment, replaced by
  the current stand-in (MAL's, else SIMKL's own), or cleared when SIMKL gives none; a named SIMKL stand-in follows
  SIMKL's score. A score with votes, or named `imdb`, is never changed. Migration 0024 marks the unlabelled ones for
  enrichment so they are fixed within a pass or two.
- **A title you add stores its ratings as the next sync would.** Adding a title, a title from the library account and
  the sync's catalogue refresh now take the IMDb and SIMKL columns from one rule, so an added title no longer shows a
  different IMDb value until its first refresh. What changes on adding: an anime whose details give neither an IMDb nor
  a MAL score no longer shows SIMKL's own score as its IMDb value (the refresh never set one either; a SIMKL library
  entry that names it still does); an IMDb value typed in for an anime is replaced by the current stand-in (MAL's,
  else SIMKL's), or cleared when there is none, at once instead of at the first refresh, and is no longer labelled
  "MAL" while it still held the typed number; a vote count without a score is not stored. A real IMDb score (named
  `imdb`, or with votes) is never relabelled or replaced on any path.
- **New anime episodes show up on the day they air.** SIMKL dates an anime episode at midnight Tokyo time, which is the
  day before in the Americas; PenguWatch kept only the date part, so every anime episode was dated a day late and a new
  one stayed "not aired" for a day after SIMKL showed it. Air dates that come with a time and zone (SIMKL episodes, its
  airing schedule and first-aired dates; TVmaze's `airstamp`) are now the date in your time zone. Stored dates are
  corrected as each title's episode list is next fetched.
- **A show counts its next episode on the day it airs**, from the episode list it already has, instead of when the list
  is next fetched (up to 20 hours later). A show you are watching is fetched again then too, when its list is over an
  hour old, in case the date moved.
- **Ticking an episode, a season or the progress counter no longer waits for SIMKL.** When the title's stored episode
  list was more than 12 hours old, the click waited for a fresh one (up to 3 seconds when SIMKL was slow, 1.5 s when it
  could not be reached). The stored list is now used at once and fetched again in the background; only a title with no
  episode list at all still waits for it.

## [0.17.0] - 2026-11-08

### Added
- **Skins and effects for themes.** A theme folder may now hold a `skin.css` (shapes, glows and textures, every rule
  scoped to the theme; the loader refuses an unscoped rule, a colour written out, a palette token, `url()` and the like)
  and an `effect.js` (a subtle animation drawn in a layer behind the whole page, never over a poster, a chip or text). The
  engine owns an effect's limits: it never runs while the system asks for reduced motion, pauses while the tab is hidden,
  draws at most 12 frames a second and slows down, then stops, when its frames run long. The page hooks a skin may rely on
  are listed in [Themes](docs/themes.md#page-hooks-a-skin-may-rely-on) and held by a test
  ([Themes: Skins and Effects](docs/themes.md#skins)).
- **Five skins**, each restyling the page's shapes (header, tabs, titles, cards, buttons) and with a subtle effect
  behind the page that adds 0.7 to 1.3 % of the main thread in the test browser ([Measuring an effect](docs/themes.md#measuring-an-effect)):
  - **Amber CRT**: the page inside an old amber monitor (dark only): a rounded bezel, monospace throughout, a status
    line, soft-key tabs F1 to F12, prompt titles with a block cursor, double-ruled cards and panels, [ BRACKETED ]
    buttons, inverse-video chips; a slow roll down the glass (6 frames a second).
  - **Cinema**: a grand movie palace at night (dark only), velvet red and near-black with warm gold: velvet curtains at
    the page's edges, the header a marquee sign framed in bulbs over a scalloped valance, ticket-stub tabs, page titles
    on a letter board, gilt poster-case cards, programme-framed panels, plaque buttons and ticket chips, in a display
    serif; the marquee's bulbs brighten in turn and a faint warm light drifts over the curtains (3 frames a second).
  - **Starship console**: a starship computer console (dark only) in teal, amber, steel blue and coral on black. An elbow
    frame joins a corner block, a thick bar along the top and a rail down the left side, where the tabs stack as solid
    colour blocks with rounded ends (on phones the elbow is the top corner and the bottom bar a row of blocks); page
    titles in condensed capitals beside a rounded bar, panels and dialogs framed by bars, cards in brackets, flat
    rounded-end buttons and chips. Two blocks at the foot of the rail brighten in turn and a faint sweep passes behind
    the header (3 frames a second).
  - **Synthwave**: 1980s neon on deep purple (dark only): a dusk header with the name on a slanted neon plate, the tabs
    as neon tubes (the open one fully lit), chrome italic titles over a striped sunset bar, slanted buttons with a double
    neon outline and slanted chips, square neon-edged cards and panels with angled header strips and a cut corner, and a
    striped sun on the horizon at the bottom of the window over a grid floor drifting slowly toward you (4 frames a
    second).
  - **Video store**: a neighbourhood rental shop in red, teal and cream (light, with an "after hours" dark): a shop-front
    header with the name on a lit sign, a striped awning with a scalloped edge and the tabs hanging from it as aisle
    signs, label-maker tape titles, clamshell tape-box cards with a labelled spine, price-sticker chips, chunky buttons
    on a counter ledge, and a faint tracking line drifting through the header (3 frames a second) while the open tab's
    sign sways a little.
- **Five more palette themes.** Catppuccin (Mocha and Latte), Gruvbox (dark and light), Tokyo Night (Night and Day), Rosé
  Pine (Main and Dawn) and One Dark (with One Light), using each project's published colours under its licence (MIT, and
  Apache-2.0 for Tokyo Night; sources and the few colours nudged to pass the contrast checks are in
  [Themes](docs/themes.md#palette-credits)). They appear in the header's theme menu, the Settings tab's "Theme for new
  browsers" and `GET /api/themes` like the others.
- **Animation on or off.** The theme menu has an "Animation" item, kept in each browser, and Settings > Display has
  **Theme animation** (`display.effects`, on by default) for browsers that have not chosen. `GET /api/themes` gives
  each theme's `skin` and `effect` URLs and the setting as `effects`.
- **Add title takes a link.** Pasting a SIMKL, TMDB or IMDb link, or an IMDb `tt` id, into the search box offers that one
  title; a line under the box says so. `GET /api/drivers` gives each driver's `takes_links` (whether a link to a title on
  its service can be pasted).
- **A household of 1 to N people** (up to 20, in effect no limit; [Configuration](docs/configuration.md#what-the-settings-mean)).
  Settings > Household lists the people with a Remove button each and **Add person**. Each person has an id
  (`person1`, `person2`, ...) that titles keep through a rename; a new person gets the next unused id, never one a
  removed person had. Removing someone takes them off their titles; a title that was only theirs goes to the first
  person, and the tab says how many before the save. Who wants a title is any set of the people: ticked in the details
  dialog, the Library card's "who" button and Add title, and with **Add for…** on Discover (**Add for me** stays one
  click). The Library's Audience filter, Up Next's chips and Tonight's Pick offer each person's own titles and the shared
  ones (two or more people); a card names one person, "Both" or "Everyone", or the names ("Ann +2" when they do not
  fit). With one person every "who" control stays hidden; with two everything scores, sorts and filters as before.
- **Shared titles count more the more people want them:** the optimizer adds the household weight once per person
  beyond the first, the likely-interest score its household bonus likewise ("Shared by 3", "Everyone wants it"),
  Tonight's Pick weighs a title two people want three times and one three or more want nine times, and the
  recommendation seeds put the titles more people want first. With two people the numbers are the ones before
  (a test pins them).
- The demo library takes `--people 1` or `--people 3`, and the browser test runs those households as the `solo` and
  `household` variants.

### Changed
- **API: who wants a title is a list of member ids (breaking, 0.x).** A title's `household_tag` (`person1`, `person2` or
  `both`) is replaced by `household` (`["person1", "person2"]`) in `GET`/`POST`/`PATCH /api/shows`, the card view, Up
  Next, `POST /api/discover/add` and the optimizer's `top_shows`; `GET /api/shows?household_tag=` by `member=<id>`
  (repeatable) and `shared=true|false`; Tonight's Pick (`POST /api/decide/pick`, MCP `tonights_pick`) takes `member` and
  `shared` instead of `household_tag`; the optimizer's `both_want_count` and the dashboard stats' `both_want_count` are
  `shared_count`; the library CSV's `audience` column is `who`, the names joined by "; "; MCP answers' `for` is a list of
  names (it was one name or "Both"). The setting `household.members` is a list of `{id, name}`; a list of names (the
  0.16 shape) is still read everywhere a value comes from: the store, a kept version, an exported file, the one-time
  import and `config.yaml`.
- **Database:** migration 0020 moves who wants each title into the table `show_household` (`person1` stays
  `person1`, `person2` stays `person2`, `both` becomes both of them, an empty or unknown value `person1`; with one
  person stored, every title is `person1`'s), checks that every title has its people, then drops
  `shows.household_tag`. The settings label "Weight of titles both want" is "Weight of shared titles".
- **The theme menu groups its 17 themes** under "Palettes" and "Skins", each by name; it stays inside the window and
  scrolls when it is taller than the window.
- The browser test reads the theme list from the theme folders, and measures the tab bar in every theme.

### Fixed
- **Add title could not find well-known titles.** SIMKL's search was asked for 10 results per type and ranked the US
  "Saturday Night Live" 11th, behind spin-offs and other countries' versions. Each type now asks for 30 (same number
  of requests, details still only for the first eight) and the results are ordered by match: an exact title first
  (also by English or alternative name, earliest year first), then titles starting with the query, then the
  catalogue's order. TVmaze searches are ranked the same way.
- **Library cards cut the service's name** ("Netf", "Prim") when three rating badges shared the poster's top edge, more so
  in a skin with a card spine. The badges now move to a second line when both do not fit.
- **Up Next's filter chips ran off a phone's screen** ("Both wa…"), in a row that scrolled sideways without a sign of it.
  They wrap onto a second line instead.

### Security
- **Base image refreshed.** The image is built on `python:3.12-slim` 3.12.16 (new digest pin), and the Debian upgrade layer
  is now rebuilt on every deploy (`APT_REFRESH` build argument, a date), so a local rebuild no longer keeps a cached layer
  with old OS packages. Fixes apt and libapt-pkg 3.0.3 (CVE-2026-109518) and zlib1g (CVE-2026-85091, CVE-2026-76844,
  CVE-2026-27171) in locally built images. The released image already had them.
- The test suite's local TLS server requires TLS 1.2 or newer (CodeQL `py/insecure-protocol`).

## [0.16.0] - 2026-11-07

### Added
- **Settings tab.** Everything that was in `config.yaml` is now changed in the app: household names, the sync schedule,
  the optimizer's weights, the daily digest (address, kind, hour, renewal warning), event webhooks, the theme and time zone,
  MCP, the Grafana address, which driver fills each data role, and a few advanced values. Changes apply at once (data
  sources, the SIMKL app name and the TVmaze request limits say "applies after a restart"), are checked against their
  ranges, are kept as versions (the last 50, restorable), and two open tabs cannot overwrite each other. A setting fixed by
  an environment variable shows "From environment" and is read-only. Export writes the settings as YAML (no address or
  secret) and Import reads such a file into the form for review. `GET /api/settings/schema`, `/api/settings`,
  `/api/settings/values`, `/validate`, `/versions`, `/export`, `/import` and `PUT /api/settings` serve it
  ([API](docs/api.md#settings); not stable, and guarded by the access token like every `/api` route). Four values that
  were fixed in the code are settings now: the renewal warning days, the optimizer's viewing window, its "not used"
  threshold and History's bulk-mark threshold.
- **`secrets.json`.** The digest address and each webhook's address and signing secret are kept in a file next to the
  database (mode 0600, written atomically), write-only through the API and never exported, logged or put in a version.
  The tab cannot point a webhook at a variable or a file for its signing secret: a `secret_env` or `secret_file` imported
  from `config.yaml` is kept read-only (or cleared with "Stop using it"), a new or changed one is refused. A typed
  signing secret needs 16 characters. An address (a webhook's or the digest's) must be `http(s)` without
  `user:password@`, and may not be this machine or a link-local address (`localhost`, `127.0.0.1`, `::1`, `169.254.x.x`,
  and numeric forms such as `2130706433`); the same check runs again on the resolved address when a call is made, so a
  name that later points at this machine is refused too. A webhook that signs with an imported variable or file can't
  be given a new address on the tab ([Security](docs/security.md#settings-and-secrets)).
- `penguwatch backup` and `scripts/deploy.sh` copy `secrets.json` with the database. `penguwatch settings check-import
  CONFIG DB` tries the one-time import of `CONFIG` on a copy of the database `DB` (which is never written) and reports
  what would change, never a value; `--live` compares an install that was already imported.
- Streaming services that came from the built-in list and that you never edited are brought up to date with the built-in
  list at each start (name, aliases, titles, bundle members; never prices, renewal dates or whether a service is active).
  Services you edited or added are never touched.
- **Edit on the Services tab.** Each streaming service has an Edit link that changes its name, price, aliases, titles
  and (for a bundle) its members in place, instead of removing the service and adding it again.
- **Browser tests in the repository.** `scripts/test-ui.sh` runs the dashboard in headless Chromium (and a pass in
  Firefox) in a locked-down container with no network ([docs/development.md](docs/development.md)).
- **History tab.** What you watched over the last 7 days, 30 days or 12 months, compared with the period before:
  hours, episodes, movies, titles started and finished, days with viewing, a chart over time, top shows, hours and
  cost per hour by service, genres, and weekday and time of day (in your time zone). Episodes marked in bulk (three or
  more with one exact timestamp) are left out unless you include them. `GET /api/history`. The demo library now has a
  year of watching, with a few bulk marks.
- **Themes.** Seven palettes (the standard look, Nord, Dracula, Solarized, E-ink, High contrast and Blueprint) picked per
  browser in the header's theme menu, which replaces the light/dark button and keeps light, dark and "like the system" as a
  separate choice. `display.theme` in `config.yaml` is the theme a browser shows until it picks one (an unknown name falls
  back to the standard look, with one warning in the log). Themes are palettes only: a folder of `theme.json` under
  `static/themes/`, checked in the tests for text contrast, status colours and the card edge ([docs/themes.md](docs/themes.md)).
  `GET /api/themes` lists them. The sign-in page follows light/dark only.
- **MCP endpoint.** An optional, read-only `POST /mcp` lets an AI assistant such as Claude Code ask about the library:
  `up_next`, `tonights_pick`, `search_library`, `title`, `schedule`, `optimizer`, `sync_status` and `history` (what
  was watched over 7, 30 or 365 days, the same data as the History tab). Off by default
  (`mcp.enabled` in config.yaml, or `PENGUWATCH_MCP_ENABLED`); guarded like the API (access token, Host and Origin
  checks, body cap); no secret is ever in an answer; calls are counted as `penguwatch_mcp_calls_total`
  ([docs/mcp.md](docs/mcp.md)). PenguWatch speaks the protocol itself: no new runtime dependency.

### Changed
- **`config.yaml` is read once.** On the first start of this version the app stores the settings in your `config.yaml`
  in its database, and from then on ignores them: the file keeps only `server.host`, `server.port` and `database.db_path`.
  The built-in list of streaming services moved out of `config.example.yaml` (it is packaged with the app).
- The default for `optimizer.max_active_services` is 3 (it was 1; `config.example.yaml` already said 3). An existing
  install keeps the value it ran with.
- A `PENGUWATCH_*` variable that pins a setting (`PENGUWATCH_TZ`, `PENGUWATCH_LOG_LEVEL`, `PENGUWATCH_NOTIFY_HOUR`,
  `PENGUWATCH_NOTIFY_KIND`, `PENGUWATCH_MCP_ENABLED`, `PENGUWATCH_GRAFANA_URL`) but holds an invalid value is ignored: the
  setting's stored value (or its default) applies and stays editable, one warning in the log names the variable and why
  (never the value), the Settings tab says so next to the setting, and `penguwatch doctor` lists it. The app still
  starts (0.15 fell back to UTC or `info` for a bad time zone or log level). `PENGUWATCH_NOTIFY_KIND` and
  `PENGUWATCH_NOTIFY_HOUR` have no default any more, so they pin the setting only when set.
- **`config.yaml` is lenient outside the bootstrap keys.** A bad `server.host`, `server.port` or `database.db_path` still
  stops the start; any other value the app refuses (an unknown driver or theme, a number out of range) is left out with
  one warning naming the key and why, its default runs, and the one-time import lists it under Settings > About.
- **Webhooks and the daily digest never call this machine or a link-local address.** Every call checks the address
  the name resolves to and refuses loopback (`localhost`, `127.0.0.1`, `::1`), `0.0.0.0`, link-local (`169.254.x.x`,
  `fe80::`) and multicast, also for `PENGUWATCH_NOTIFY_URL` and webhooks imported from `config.yaml`. LAN addresses are
  fine. A receiver or ntfy server on the same host must be reached by the host's LAN address; in a rootless Podman
  container `host.containers.internal` can be link-local and is then refused too.
- **Webhook errors are coarse.** The System tab, `GET /api/webhooks` and `/metrics` describe a failed call as
  `delivered`, `redirect not followed`, `refused by the receiver (HTTP 4xx)`, `server error (HTTP 5xx)`, `timed out` or
  `could not connect`: no status code, exception name or receiver text (they could repeat an address).
- **The daily digest no longer uses a proxy.** Like the webhook client already did, its HTTP client ignores the proxy and
  certificate variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `SSL_CERT_FILE`), so a proxy can't route a call around
  the address check; the ntfy server or receiver must be reachable directly.
- **A webhook in `config.yaml` that signs with another variable or file is not imported.** The one-time import keeps a
  `secret_env` only when it is named `PENGUWATCH_WEBHOOK_...` and a `secret_file` only under `/run/secrets/`; any other
  leaves that webhook out (it would send unsigned), named in Settings > About. Rename the variable, or add the webhook
  again on the tab with a stored signing secret.
- **Compose files.** `docker-compose.yml` and `compose.release.yaml` pass `PENGUWATCH_LOG_LEVEL`, `PENGUWATCH_NOTIFY_KIND` and
  `PENGUWATCH_NOTIFY_HOUR` as `${NAME:-}` (empty, which counts as unset) instead of `info`, `ntfy` and `9`.
- The header's light/dark pick moved from `localStorage` `penguwatch.theme` to `penguwatch.mode`; the first page load keeps an
  existing pick.
- Tonight's Pick keeps its choosing rules in one place (`penguwatch.pick`), shared with the MCP tool; the endpoint's
  behaviour is unchanged.
- The test container runs as an unprivileged user with a read-only root filesystem, dropped capabilities and size limits.

### Upgrading from 0.15
- **Your `config.yaml` is imported once, then ignored** (except the listen address and the database location). Every
  setting it sets is stored with the same value, so nothing changes in behaviour; the one default that moved,
  `optimizer.max_active_services` (1 to 3), is stored as `1` for a file that did not set it. Webhooks move over with their
  addresses going to `secrets.json`; your `services:` list seeds the Services tab; your own rating sources become ordinary
  ones you can edit; a SIMKL client ID or token in the file moves into the stored login. Check **Settings > About** for
  anything the import skipped. Editing `config.yaml` later changes nothing; use the Settings tab (or Import).
- **Environment variables that pin a setting.** A set variable still wins, and the tab shows it read-only: `PENGUWATCH_TZ`
  (time zone), `PENGUWATCH_LOG_LEVEL`, `PENGUWATCH_NOTIFY_KIND`, `PENGUWATCH_NOTIFY_HOUR`, `PENGUWATCH_NOTIFY_URL` (the digest
  address), `PENGUWATCH_MCP_ENABLED` and `PENGUWATCH_GRAFANA_URL`. Remove a variable (and restart) to edit its setting on the
  tab. **If you keep your own copy of `compose.release.yaml` or `docker-compose.yml`,** take the new file or change the
  `PENGUWATCH_LOG_LEVEL`, `PENGUWATCH_NOTIFY_KIND` and `PENGUWATCH_NOTIFY_HOUR` lines to `${NAME:-}`: the old defaults
  (`info`, `ntfy`, `9`) would pin those three settings.
- **Back up `secrets.json`** (in the data folder, `/app/data` in the container) together with the database. The
  database download (`/api/export/backup.db`) deliberately does not include it. `penguwatch backup` and `scripts/deploy.sh`
  do.
- **Going back to 0.15** works on the migrated database but reads `config.yaml` again and does not see changes made on the
  tab; restore the backup you took before upgrading to return cleanly.

### Fixed
- On a window about 1280 px wide the tab bar no longer cuts off its last tabs: it shows the short names (Plan, Pick, Schedule...)
  when the full ones do not fit, and only icons below about 1100 px. It measures, so it also adapts to the theme and font.
- Searching for `%` or `_` finds titles that contain those characters instead of matching everything.
- The SIMKL account details are not fetched again for five minutes after a failed fetch, so a page that polls the sync
  status does not call SIMKL on every poll while it is unreachable.

## [0.15.2] - 2026-11-06

### Fixed
- The project page on PyPI shows the README's screenshots, logo and links: they now use full GitHub addresses, since
  PyPI cannot follow the relative paths that only work on GitHub.

## [0.15.1] - 2026-11-06

### Fixed
- Tidy up: the "untouched for" period is read as a number before it is shown (it was put into the page as it came).
- Release notes on GitHub link to the documents of that version instead of relative paths that did not work there.

### Changed
- The README shows the PyPI version, the release workflow status and the licence.

## [0.15.0] - 2026-11-06

The first public release.

### Changed
- **Drivers.** Everything PenguWatch learns from or sends to a service goes through a driver that declares its
  capabilities (catalogue, library sync, schedule, discovery, ratings); SIMKL is the default driver for every role, and
  config.yaml's new `drivers:` section picks the driver per role ([docs/drivers.md](docs/drivers.md)). The sync engine
  (outbox, review mode, back-off, pulls) no longer depends on SIMKL. Your library, watch history, ratings, pending
  changes and SIMKL login carry over: the database migrates on the first start.
- **API (breaking):** titles, episodes, search and discover results carry `ids` (`{"simkl": 1, "imdb": "tt…"}`)
  instead of `simkl_id`, `imdb_id`, `tmdb_id` and `tvdb_id`; adding a title takes `ids`. The SIMKL routes moved to
  `/api/drivers/simkl/...` (status, connect, credentials, disconnect, sync, diagnose) and `/api/catalog/search`;
  `DELETE /api/shows/{id}` takes `remove_from_library`. Webhook payloads are version 2 (a title's `ids`). The
  Prometheus gauges `penguwatch_simkl_*` are `penguwatch_library_*{driver}`, the OpenTelemetry metrics
  `penguwatch.simkl.*` are `penguwatch.upstream.*` (by service), `penguwatch.sync.changes` and `penguwatch.library.*`.

### Fixed
- Keeping edits for the account: a newer change replaces the older unapproved ones it contradicts; an add made before
  the first login only adds when the account lacks the title (the account's state wins otherwise); unapproved rows of
  an inactive driver cannot be declined; a batch whose push raised an unexpected error is not resent at once.
  The adds held before the first login are resolved only after the whole full pull succeeded; edits made meanwhile wait
  for your decision instead of being dropped; rows that cannot be declined can be dropped without restoring; a trimmed
  watched row's description follows its episodes; a newer status removes an older unapproved removal.

### Added
- **A `local` library driver:** `drivers: {library: local}` keeps your library, watch history and ratings only in
  PenguWatch, with no account (titles still come from the catalogue). Nothing is queued, sent or pulled, and the
  header reads "Local only". Switching between `simkl` and `local` deletes nothing: changes queued for SIMKL wait and
  are delivered when it is the library driver again, and titles added while local are never removed by a later pull.
  Edits you make while local to titles SIMKL knows are kept as unapproved changes: after switching back they wait in
  Review pending changes, a pull leaves those titles alone, and you approve (send) or decline (take SIMKL's version) them.
- **`drivers: {schedule: [], discovery: []}`** turn the Air Schedule and calendar feed, or Discover, off (the tab
  shows a short note). `catalog` still needs a driver.
- The page no longer names a service: the header pill, Services & Sync, the connect flow, review, the add dialog,
  details links and the rating sources all come from `GET /api/drivers`, which now also reports each driver's label,
  connect kind, extras, title link template and rating sources, whether the library has an account (`remote`) and how
  many changes wait for an inactive driver. In SIMKL mode the page looks and works as before.
- **A TVmaze driver (no account needed).** `drivers: {catalog: [tvmaze, simkl], schedule: [tvmaze]}` finds TV shows
  at [TVmaze](https://www.tvmaze.com/api), fills their episode lists, upcoming episodes and TVmaze rating, and
  PenguWatch credits TVmaze as its licence (CC BY-SA 4.0) asks ([docs/drivers.md](docs/drivers.md#tvmaze)). A rating
  source of a driver may now live in `title_ratings` instead of a column of `shows`; such built-in sources are listed
  read-only in `/api/rating-sources`, and `GET /api/drivers` lists each driver's `attribution`.
- **Driver credits in the page.** Every running driver whose data licence asks for a credit (today TVmaze: "TV data from
  TVmaze", linked) is credited in a line at the foot of every tab, on Services & Sync and in the details of a title that
  has its id. The text and link come from `GET /api/drivers`; with the default SIMKL setup nothing is shown.
- **Docs: writing a driver.** [Drivers](docs/drivers.md#writing-a-driver) is now a complete guide (terms to check, package
  layout, class attributes, capabilities and errors, ids, the rate limiter, rating sources, the guard tests, recorded-answer
  tests, a worked catalogue-only example). The SIMKL sync page is now [Sync](docs/sync.md): the generic engine, then
  SIMKL. The README says how to run without a SIMKL account and what that gives up, and `config.example.yaml` has a
  commented example.
- **Native installs on Windows, macOS and Linux, no container needed.** `install.sh` (Linux, macOS) and `install.ps1`
  (Windows) are release assets: they check the wheel and the hash-locked dependency list against `SHA256SUMS`, download a
  pinned [uv](https://docs.astral.sh/uv/) (checked by sha256), install a private Python 3.12 and the locked
  dependencies (`--require-hashes --only-binary :all:`), and start PenguWatch in the background on
  `http://127.0.0.1:8080`. Options: `--version`, `--host`, `--port`, `--user`, `--no-service`, `--no-browser`, `--yes`,
  `--from DIR`, `--uninstall` (your data stays). Running the script again upgrades, after a backup and with the listen
  address kept. The container stays a deployment option. See [docs/install.md](docs/install.md).
- **`penguwatch service install|uninstall|status`** (with `--user`, `--host`, `--port`, `--dry-run`): a hardened systemd
  unit (throw-away user, no capabilities, read-only system; `systemd-analyze security` about 1.2) or a user unit, a
  macOS LaunchDaemon with its own account or a LaunchAgent, or a Windows logon task that runs the new windowless
  `penguwatchw`.
- **`penguwatch backup`** copies the database (a consistent snapshot, safe while it runs) and the sessions file into a
  timestamped folder, and **`penguwatch doctor`** checks the port, config file, data folder, time zone and SIMKL.
- **`penguwatch.env`**, next to `config.yaml`: where a native install keeps the access token, the notification URL and
  other secrets. The installer creates it empty and owner-only; the program loads it however it was started, and no
  secret is written into a service definition or printed.
- CI installs the release files with the scripts on Linux, macOS and Windows, checks that the service answers, that the
  settings file reaches it, an upgrade and the uninstall.

### Changed
- `tzdata` is a dependency on Windows, which has no time zone database of its own (the household time zone needs one).

## [0.14.0] - 2026-11-04 (not published)
The first public release.

### Added
- **Install it two ways.** `uv tool install penguwatch` (or `pipx install penguwatch`) gives you a `penguwatch`
  command, and the container image `ghcr.io/pengupowered/penguwatch` (Intel/AMD and ARM, including a Raspberry Pi)
  runs with Docker or Podman. The image is built from the very same package, and `compose.release.yaml` runs it.
  See [docs/install.md](docs/install.md).
- **`penguwatch` command:** `penguwatch` (or `penguwatch serve`) starts the server, with `--host`, `--port`,
  `--config` and `--data-dir`; `penguwatch init-config` writes an example `config.yaml` for you to edit;
  `penguwatch paths` shows where your config and data are; `penguwatch --version`.
- **Per-user folders.** Installed with uv or pipx, the config and the database live in your own folders (on Linux
  `~/.config/penguwatch` and `~/.local/share/penguwatch`, with the usual places on macOS and Windows). It listens on
  this computer only (`127.0.0.1`) unless you say otherwise.
- **Tracking:** every show you are watching with its exact next episode, episode-level tracking for shows, anime and
  movies, and Tonight's Pick.
- **Two-way SIMKL sync** with an outbox that survives restarts and a review mode where nothing is sent or applied
  until you approve it.
- **Subscription optimizer and rotation planner:** which services to keep, pause or cancel month by month, with
  bundles, renewal dates, price history and cost per hour watched.
- **Discover, household and calendar:** trending and "because you liked" picks, two people with "who wants to watch",
  an iCal feed with renewal and "cancel by" reminders, and a daily ntfy or webhook digest.
- **Your own rating sources.** Bring ratings from anywhere (Letterboxd, a spreadsheet, a friend): define a source in
  `config.yaml` or the API, import up to 1000 values at a time matched by id or by title and year, then sort
  (`sort_by=rating:<source>`) and filter (`min_rating=<source>:<value>`) the library by it. The CSV export gets a column
  per source and the backup carries the values. SIMKL and IMDb appear in the same list as built-in sources.
- **Event webhooks.** `webhooks:` in `config.yaml` sends signed JSON (HMAC-SHA256) to your URLs for `title.added`,
  `title.status_changed`, `title.rating_changed`, `episode.watched`, `episode.airs_today` and `sync.failed`, with
  bounded queues, retries and no redirects; their state is on the System tab and in `/metrics`.
- **A documented API.** Every route has an OpenAPI tag and summary, [docs/api.md](docs/api.md) lists the stable
  endpoints, and [docs/extending.md](docs/extending.md) has complete examples for pushing ratings and receiving webhooks.
- **Built for a home network:** an optional access token, protection against DNS rebinding and cross-site requests,
  a non-root read-only container, Prometheus metrics and optional OpenTelemetry export.

### Changed
- The example `config.yaml` no longer sets `server.host` or `database.db_path`; leave them out to get the defaults
  above. The container and `docker compose` behave as before, and your existing `config.yaml` keeps working.

[Unreleased]: https://github.com/pengupowered/penguwatch/compare/v0.18.2...HEAD
[0.18.2]: https://github.com/pengupowered/penguwatch/compare/v0.18.1...v0.18.2
[0.18.1]: https://github.com/pengupowered/penguwatch/compare/v0.18.0...v0.18.1
[0.18.0]: https://github.com/pengupowered/penguwatch/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/pengupowered/penguwatch/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/pengupowered/penguwatch/compare/v0.15.2...v0.16.0
[0.15.2]: https://github.com/pengupowered/penguwatch/compare/v0.15.1...v0.15.2
[0.15.1]: https://github.com/pengupowered/penguwatch/compare/v0.15.0...v0.15.1
[0.15.0]: https://github.com/pengupowered/penguwatch/releases/tag/v0.15.0
