# Security

PenguWatch is meant for a home network. It has no user accounts: one shared access token protects it, and it is
built so that a web page you visit elsewhere cannot use your browser to reach it.

## Access token

> [!IMPORTANT]
> Without a token, anyone who can reach the port can read and change your library and your tracker link. The System
> tab shows a warning while no token is set.

What an anonymous client on your network can do in open mode: read and change everything in the library, **connect the
app to their own library-service account** (your later changes are then sent to them), approve and push queued changes, download
a backup of the database, and trigger the webhook and notification tests. Both compose files publish `0.0.0.0:8080`, so
a container is reachable from the whole LAN from its first start: set the token before you first start it, or publish
the port on `127.0.0.1` only. Over plain `http://` the token and the sign-in cookie can be read by anyone on the same
network, so use HTTPS (a reverse proxy) if that matters to you.

Use at least 20 random characters. A shorter token is accepted, but PenguWatch logs a warning at start-up (with its
length, never the token) and the System tab and the Settings tab show a warning while it is short:
`openssl rand -hex 24` is a good one.

Generate a token and put it in `.env` (container) or in `penguwatch.env` next to `config.yaml` (a native install, see
[Install](install.md#settings-and-secrets)), then restart:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
# .env
PENGUWATCH_ACCESS_TOKEN=<the token>
```

* **Browsers** get a sign-in page once and then an `HttpOnly`, `SameSite=Strict` cookie that lasts
  `PENGUWATCH_SESSION_MAX_AGE_DAYS` (default 30, at least one hour). Set `PENGUWATCH_COOKIE_SECURE=1` when you serve
  PenguWatch over HTTPS: the cookie is then marked `Secure`, and every answer carries
  `Strict-Transport-Security: max-age=31536000`, so browsers that saw it use only HTTPS for this name for a year (no
  `includeSubDomains`). Only set it when HTTPS works for good: going back to plain HTTP means waiting out that year or
  clearing it in each browser.
* **Signing out:** the Services & Sync tab has a Sign-in card. **Sign out** ends this browser's sign-in (a copy of its
  cookie stops working too). **Sign out everywhere** ends every browser's sign-in at once without changing the token,
  for a lost device. Both are kept in `sessions.json` next to the database (mode 0600, no usable cookie in it).
  Deleting that file undoes them; if it cannot be read, every sign-in is refused until it is fixed, and the log says
  so. Scripts with the bearer token and the calendar feed are not affected. A page left open in a browser whose
  sign-in ended goes to the sign-in page at its next request.
* **Scripts and Prometheus** send `Authorization: Bearer <token>`. Those that only read can use the read token instead
  (below).
* **Open without the token:** `/api/health` (for uptime monitors), the sign-in page (`/login`), the web app manifest,
  the service worker and `favicon.ico` (they contain no data), the static files under `/static/`, and
  `/api/calendar.ics` with its `?key=`.
* **The calendar feed** (`/api/calendar.ics`) also accepts `?key=<calendar key>`, because calendar apps cannot send
  headers. The key is derived from the token (or from the session secret, below) and shown on the Air Schedule tab, to
  a browser signed in with the access token only (the read token never gets it). Treat that URL like a password: it
  reveals your schedule, the titles you are watching and your services' renewals with their prices (not the rest of your
  library or your tracker login). Without a session secret the key is also a check of guesses of the access token
  (anyone holding it can try guesses offline), so keep it as private as the token.
* **Wrong credentials are throttled.** Every failed one counts: a wrong Bearer token (the access token or the read
  token), a wrong token typed on the sign-in page. After 5 within a minute from one address, that address's tokens
  and sign-in attempts are refused with `429` (and `Retry-After`) without being checked, until the oldest failure is
  a minute old. After 20 within a minute from all addresses together, every address that has not signed in within the
  last day is refused the same way. A sign-in form posted from another site is refused (`403`) before it counts, so a
  web page cannot use your browser to drive the count. Wrong calendar keys are counted the same way in a throttle of
  their own, which refuses only calendar keys: a web page you open can load the calendar URL with a wrong key (an
  image needs no Origin check), but that never stops sign-in or a script's token.
  Never refused: a signed-in browser (its cookie) and the right read token; the right calendar key too, while its
  address's calendar keys are throttled, **only when a session secret is set** (the key then comes from that random
  secret and cannot be found by guessing). Without one the key comes from the token, and each guess of the token is a
  key to try, however long the token, so the right key waits out the minute like a wrong one. Under rootless Podman
  every client has the same address (see Limits): a device on your network that sends wrong tokens stops scripts and
  Prometheus that use the access token, and new sign-ins, for as long as it goes on (give clients that only read the
  read token); a web page that loads the calendar URL with wrong keys stops your calendar apps for as long as it goes
  on, unless a session secret is set.
* Changing the token signs everyone out and changes the calendar key.
* **The read token** (`PENGUWATCH_READ_TOKEN`, optional) is a second token for clients that only read: AI assistants
  over [MCP](mcp.md), Prometheus, dashboards. With `Authorization: Bearer <read token>` a client may read the API
  (every `GET` and `HEAD` under `/api/`), `/metrics` and `/openapi.json`, and call `POST /mcp` (whose tools only read).
  Everything else is refused with `403`: every change, the bulk exports (`/api/export/backup.db`, the library CSV),
  the calendar feed and signing out everywhere; it is no password for the sign-in page. So are the reads that ask
  SIMKL with your login or spend the rate limits you share with the page: Discover (`/api/discover/...`), the
  catalogue search (`/api/catalog/...`), a driver's diagnosis (`/api/drivers/<driver>/diagnose`) and an episode list
  with `refresh=true` (without it the stored list is read as usual). It never gets the calendar key: `calendar_feed`
  in `GET /api/system` is `null` for it, and no other answer it may read carries the key or anything else derived from
  the access token. It is never slowed down by the throttle, so it must be random, not a word or a phrase you made
  up, and long: one shorter than 32 characters, or equal to the access token, is ignored with an error in the log.
  Make it with `openssl rand -hex 24`. It needs the access token
  (without one, everything is open anyway). Changing it needs a restart; nothing else changes.
* **The session secret** (`PENGUWATCH_SESSION_SECRET`, optional, at least 16 random characters) signs the sign-in
  cookies and the calendar key instead of the token. Without it, a copied cookie or calendar URL lets its holder check
  guesses of the token offline; with it, neither says anything about the token, and the right calendar key is accepted
  while wrong ones from its address are throttled (above). **Recommended when calendar apps subscribe to the feed of a
  PenguWatch under rootless Podman**, where every client shares one address. It must be random: make it with
  `openssl rand -hex 32` and keep it in `.env` with the token. PenguWatch never makes one for you: setting it, or
  changing it, signs every browser out once and **changes the calendar URL** once (subscribe again from the Air
  Schedule tab). Empty, as by default, nothing changes: the same cookies and the same calendar URL as before.
* The token is kept as you wrote it in `.env`. (homeguard, the guards' library, can check a hash of the token instead;
  PenguWatch does not offer that yet: the System tab, the Settings tab and the install checks read the token itself.)
* After rolling back to a version without sign-out, copied cookies that were signed out work again: change the token
  after such a rollback.

## What PenguWatch accepts from SIMKL and TVmaze

* **Redirects stay on the host.** Every request to SIMKL carries your app id (`simkl-api-key`) and, with a login, the
  access token; HTTP libraries drop only the `Authorization` header when a redirect leaves the host. PenguWatch does not
  let the library follow redirects: it follows one itself only when the target is `https` on the same host and port as
  the request (a relative `Location` is the same host; TVmaze's `/lookup` redirect to the show is one), at most three
  in a row. Any other redirect is an error that names the target's host (never the path or query), and nothing is sent
  to that host. The login calls (device code, token renewal) follow the same rule.
* **Replies are read up to a size limit** (Settings, Advanced; [Configuration](configuration.md#what-the-settings-mean)):
  the body is streamed and counted after decompression, an error answer is read only up to 4 KB, and a reply over its
  limit is dropped without being parsed. Decompression is done by
  PenguWatch, not by the HTTP library: the raw bytes are inflated with zlib a bounded piece at a time, so memory stays near
  the limit however small the reply is (a few KB of stacked or repeated gzip cannot inflate to gigabytes). A reply with
  more than one content coding, or one that is not gzip or deflate, is refused ("could not be read") without being
  inflated, and a `Location` with a user name or password is refused too. A limit still costs about 8 times its size in
  memory to parse, and the container is capped at 1.5 GB of memory by default (under podman-compose 1.0.6 it may also
  use as much swap: see [Operations](operations.md)), so a library limit above about 150 MB needs a bigger cap.
* **Logs never carry a statement's values.** `httpx`, `httpcore` and `aiosqlite` are pinned at WARNING: `aiosqlite` logs
  every SQL statement with its parameters at DEBUG, and the stored login tokens are parameters. Turning the log level to
  Everything (for debugging) does not bring that back.

## Settings and secrets

Settings are changed on the Settings tab, through `/api/settings*`. These routes need the access token like every
other `/api` route, and are never open: **with a token set, whoever can sign in can change settings; without one,
anyone who can reach the port can**, exactly as they can already change your library. What the settings add to that is
the ability to point the daily digest and the event webhooks at any address, so the tab shows the no-token warning at its
top. Set the token.

* **Secrets file.** The digest address and each webhook's address and signing secret are kept in `secrets.json` next to
  the database (`/app/data/secrets.json` in the container): mode 0600, written atomically, in the data folder, which the app makes 0700 at start (the container image creates it 0755; native installs create it 0700). They
  are **write-only**: no API answer, page, Export, saved version, log line, error message or telemetry attribute carries
  one (the tab shows "set" and the address's host). The SIMKL login stays in the database, as before.
* **Back it up with the database.** `penguwatch backup` and `scripts/deploy.sh` copy it (privately). The downloadable
  `backup.db` is deliberately without it, so that file stays safe to keep anywhere; see [Operations](operations.md#backups-and-exports).
* **Pinned by the environment.** A secret or setting set by an environment variable (for example
  `PENGUWATCH_NOTIFY_URL`) cannot be changed through the API; a write is refused with the variable's name.
* **Webhook restrictions.** A webhook's signing secret is signed into every delivery it makes, so the page and the API
  never let a caller choose where that secret comes from: a save that sets a new or changed `secret_env` or
  `secret_file` is refused. One imported from a 0.15 `config.yaml` (which the import keeps only when it is named
  `PENGUWATCH_WEBHOOK_...` or is a path under `/run/secrets/`) can be kept or cleared, nothing else, and while a webhook
  still reads it, its address can't be changed either. Without that, anyone able to write settings could have the server
  sign with a secret of their choice (`PENGUWATCH_ACCESS_TOKEN`, `/etc/passwd`, ...) and send the result to their own
  address, to guess it offline. Webhook items are matched to the stored ones by id, never by name. A typed signing secret
  must be at least 16 characters.
* **Addresses (SSRF).** A webhook address and the digest address must be `http` or `https` with a host and a valid
  port, without `user:password@`, and not this machine or a link-local address: `localhost`, loopback, `0.0.0.0`,
  link-local (`169.254.x.x`, the cloud metadata address included), multicast, IPv4-mapped forms and numeric spellings such
  as `2130706433` or `0x7f.1` are refused when saved. Every call checks again, on the address the name resolves to, and
  connects to that checked address (TLS still verifies the name), so a name that later points at this machine (DNS
  rebinding) gets nothing. This also covers `PENGUWATCH_NOTIFY_URL` and imported webhooks. LAN addresses stay allowed.
  Redirects are not followed, and the two HTTP clients ignore proxy variables, so nothing routes around the check.
* **Coarse errors.** A failed webhook or digest call is recorded as `redirect not followed`, `refused by the receiver
  (HTTP 4xx)`, `server error (HTTP 5xx)`, `timed out` or `could not connect`, never with the receiver's text or the
  exception's message; a failing settings applier is logged with its exception type and frames, never its message.
* **Errors** name the field, never repeat what you typed.
* **Settings are rate-limited** (saves, validation and import) and subject to the same Host, Origin and body-size checks
  as every write.

## Always on

* **Host check:** requests whose `Host` header is not an IP address, `localhost`, a single-label name, a name ending
  in `.local`, `.lan`, `.home.arpa` or `.internal`, or one listed in `PENGUWATCH_ALLOWED_HOSTS` are refused
  (protection against DNS rebinding). Add the other names you use, for example `penguwatch.example.net`, or
  `.ts.net` for Tailscale.
* **Cross-site requests** cannot change data: a browser request that changes something must carry the app's own
  `Origin` (or one listed in `PENGUWATCH_ALLOWED_ORIGINS`), and without an `Origin` its `Sec-Fetch-Site` must say
  same-origin. Scripts that send neither header pass this check and rely on the token.
* **Request bodies** are size-capped (`PENGUWATCH_MAX_BODY_BYTES`, default 256 KiB), inputs are validated and bounded,
  and some endpoints (sync, search, backup, diagnostics) are rate-limited.
* **Content Security Policy:** scripts only from the app itself, no inline scripts or event handlers, no plugins, no
  framing by other sites. No inline styles either: `style-src` is the app itself plus the hash of the sign-in page's one style block, with no
  `'unsafe-inline'`. Images may come from any HTTPS host (posters come from the catalogue services' image servers: SIMKL's, with the default driver,
  and TVmaze's when that driver is used).
* **Logs and telemetry** never contain tokens or API keys, and request logs never include query strings (so the
  calendar key is not logged); exported telemetry carries no titles or search text (see [Operations](operations.md)).
* **CSV export** neutralises spreadsheet formulas in titles that come from the catalogue services.

## The MCP endpoint

`POST /mcp` ([MCP](mcp.md)) is **off by default** (`mcp.enabled`). When on, it is guarded exactly like the API: the Host
check, the cross-site rule, the body cap and the access token (with no token set it is open, like the API). It accepts
only `application/json` bodies and its answers are never cached. Its tools only read, and no tool returns a secret, but:

* **Give MCP clients the read token** (`PENGUWATCH_READ_TOKEN`, above), not the access token. With the read token a
  client can read and call the tools, and every change, the backup download, the account links and the reads that
  call SIMKL on your behalf are refused. It is
  also never throttled, so a device sending wrong tokens does not cut the assistant off. The access token works too,
  but it is the full admin token: a client that holds it can also write the library, connect and disconnect the
  library service's account and download a backup through the API. Keep either out of project files (see
  [MCP](mcp.md#keep-the-token-out-of-project-files)).
* **Answers go to the assistant's provider.** Whatever a tool returns (titles, progress, ratings, service names and prices)
  is sent to the AI service you use as part of your conversation.
* **The token crosses the network in clear** over plain HTTP, as on the web page.
* **Rate limit:** 120 calls a minute per client address, answered with `429` as a JSON-RPC error; under rootless Podman
  every client shares one address (see Limits).

## The container

* Runs as uid 10001, not root, with a read-only root file system, `/tmp` as tmpfs, all Linux capabilities dropped and
  `no-new-privileges` (see `docker-compose.yml`).
* Writes only to `/app/data` (the `penguwatch_data` volume). The database and its WAL files are created with mode
  0600, and so is `secrets.json`; the backups `scripts/deploy.sh` keeps are private to your user.
* Python packages are installed from hash-locked files and the base image is pinned by digest
  (see [Supply chain](supply-chain.md)).
* An older data volume created by a root-run container needs a one-time `chown -R 10001:0`.

## Limits

* The throttle of wrong credentials and the rate limits work per client address. Rootless Podman's port forwarding does
  not pass client addresses through, so there they apply to all clients together: wrong tokens from one device refuse
  the access token of every other device for a minute (signed-in browsers, the read token and the calendar key keep
  working), and wrong calendar keys from one device or web page refuse every calendar app's key for a minute (unless a
  session secret is set; sign-in and tokens keep working). The token is the real control.
* Behind a reverse proxy, the app sees the proxy's address for every client, because it does not read `X-Forwarded-For`
  (proxy headers are off). Every client behind a reverse proxy on the same host therefore shares one address, and one
  throttle and one set of limits.
* There are no per-user accounts or roles: whoever has the token can do everything, including connecting or
  disconnecting the library service's account and downloading a backup.
* Do not expose PenguWatch directly to the internet. Use a VPN (WireGuard, Tailscale) or a reverse proxy with its own
  authentication if you need it away from home.

## Reporting a vulnerability

Please report it privately through the repository's Security tab (Report a vulnerability) rather than in a public
issue; [SECURITY.md](../SECURITY.md) says how.
