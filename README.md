# MusicBrainz & ListenBrainz Metadata Plugin

Official MusicAre **metadata** plugin, written in **100% Pure-Python**. It implements the
`musicare_metadata_plugin_sdk` contracts and is loaded by the MusicAre metadata runtime
(`musicare_plugin_sdk`, `pluginSdkVersion 8.0.0`). It replaces the archived Dart bytecode
plugin (`gyawun_metadata_plugin`), whose behaviour it preserves.

Providers: **MusicBrainz** (search, releases, release groups, recordings),
**ListenBrainz** (token, liked tracks, user playlists, radios, algorithmic playlists,
artist popularity, listening history), **Wikidata** (artist images, via the MediaWiki API)
and **Wikimedia Commons** (image URLs).

## Why it exists

The old plugin ran as `.evc` bytecode on `dart_eval 0.8.5`. That runtime cannot catch an
**asynchronous** failure, so a network error could not be routed into the plugin's error
handling — a runtime constraint, not a coding slip. Running the same logic as ordinary
Python removes that class of bug, drops the hand-patched binding layer and the three-repo
build chain.

## Requirements

- **100% Pure-Python**: no native extension (`.so`, `.pyd`, `.dylib`, `.dll`) and no
  dependency with compiled parts. The only runtime dependency is **`certifi`** — pure
  Python, vendored into `plugin.zip`: the CPython embedded in the Android app ships no CA
  store, so without it HTTPS fails with `CERTIFICATE_VERIFY_FAILED`. It is the same reason
  the YouTube audio plugin vendors it.
- `pluginSdkVersion: 8.0.0`. The matching host SDK is `musicare_metadata_host_sdk`.
  **The plugin requires a host SDK `8.0.0`**: an app on a different major refuses to load
  it (the user sees the update page). `8.0.0` moves authentication into the shared
  `musicare_plugin_auth` contract — `IAuth.status() -> AuthStatus` replaces
  `is_authenticated`, the actions carry an `Account`, and the credentials live in the
  plugin's **data directory** (`AuthContext.data_dir`, passed by `/load_plugin` next to the
  code directory). The earlier breaking steps: `7.0.0` replaced `ICore` with the optional
  `IListen.record(ListenEvent)` (the listening history, no `support()` method — the support
  contact is the manifest's `repository` field); `6.0.0` dropped the `collaborative` flag
  from playlist writes; `5.0.0` made `IPlaylist.add_tracks` return an `AddTracksResult`
  instead of `void`.

## Layout

```text
plugin.json          # manifest (id, packageId, type, version, pluginSdkVersion, …)
src/
├── main.py          # get_plugin() factory, called by the runtime
├── plugin.py        # wires the segments and exposes the interfaces
├── net/             # HTTP transport: stdlib client (certifi TLS, User-Agent,
                     # Retry-After, X-RateLimit-*, throttles, keep-alive)
├── service/         # ListenBrainz service: token, library, playlists and the
                     # authenticated transport (submit-listens included)
├── shared/          # helpers every segment uses: payload mapping (mapping.py),
                     # playlist documents (jspf.py), endpoints and URI/cover
                     # conventions (providers.py)
├── images/          # Wikidata MediaWiki API (P434/P18) and Wikimedia Commons URLs
└── segments/        # one module per interface: listen, search, album, artist,
                     # track, playlist, user, auth, browse
test/                # pytest suite (offline by default, live tests behind -m live)
```

## Contract coverage

| Interface | Method | Status |
| --- | --- | --- |
| `IListen` | `record` | implemented: ListenBrainz `submit-listens` (`playing_now` and `single`) |
| `ISearch` | `chips`, `all`, `tracks`, `albums`, `artists` | implemented against MusicBrainz |
| `ISearch` | `playlists` | implemented: local filter over the user's saved ListenBrainz playlists |
| `IAlbum` | `get_album`, `tracks`, `save`, `unsave` | implemented |
| `IArtist` | `get_artist`, `top_tracks`, `albums`, `related`, `save`, `unsave` | implemented |
| `ITrack` | `get_track`, `radio`, `save`, `unsave` | implemented |
| `IPlaylist` | `get_playlist`, `tracks`, `create_playlist`, `update_playlist`, `delete_playlist`, `add_tracks`, `remove_tracks`, `save`, `unsave` | implemented |
| `IUser` | `me`, `saved_tracks`, `saved_albums`, `saved_artists`, `saved_playlists` | implemented |
| `IAuth` | `status`, `start`, `complete`, `cancel`, `logout` | implemented (token form, account from the stored credentials) |
| `IBrowse` | `sections`, `section_items` | implemented |

A method left unimplemented is reported as `unsupported` by the runtime. A provider
without listening history leaves `listen` to the base class, whose method raises
`NotImplementedError`: that is how the host **derives** the capability, with no declaration
to keep in sync.

### Behaviour notes

- Albums are addressed as `rg:<release-group-mbid>` or `<release-mbid>`. A release group
  is resolved to its first release for the track listing; cover art is taken at the
  release-group level (see below).
- A `Track` always carries a complete `Album` and complete `Artist`s, as the contract
  requires; when MusicBrainz returns a recording without a release, the album comes from
  the surrounding context (album page, playlist entry).
- When a recording exists in several publications, the album is chosen **deterministically**
  instead of by MusicBrainz's response order, and **at the album level**: a release group
  whose primary type is `Album` (with no secondary type such as Compilation/Live/Remix) is
  preferred over a single, an EP or a compilation, so the track points at its own album even
  when that album came out later than a single. Among the remaining candidates the criteria
  are ascending date (a missing month/day counts as the end of its period, the way
  MusicBrainz orders them), non-studio editions deprioritised and official prints preferred;
  the release id breaks ties. This matters because the bulk `recording?query=…` search used
  by `saved_tracks` returns `releases` in a **different** order than the direct lookup, so
  taking `releases[0]` could land the album on a "Summer Hits" compilation — measured on
  *Fenomeno*: before the fix the liked track pointed at the **single**'s release group while
  the album page showed the album. A release hint carried by the entry wins over the sort (a
  liked feedback's `track_metadata.mbid_mapping.caa_release_mbid`, when ListenBrainz stored
  one; the app's own feedback usually leaves `track_metadata` empty). `saved_albums` is
  unaffected: it resolves the saved release-group id directly. `saved_artists` resolves the
  page with a single batched `artist?query=arid:…` search (one request per 50 ids),
  matching entries by id in saved order; ids the provider does not return are dropped,
  as with recordings.
- **Covers are taken at the release-group level** (`coverartarchive.org/release-group/<id>/front-<size>`):
  the one canonical front image per album. `build_album` uses the group cover whenever the
  release payload carries a release group and falls back to the release cover only when the
  group is absent. A release is one edition, so this is what makes the album page, the saved
  tracks, the tracks built from a recording and the playlists written by the plugin show the
  **same** picture. The Cover Art Archive exposes a group's front image as long as any of its
  releases has one; whether the group has one is not in the MusicBrainz payload, so "group
  present → group cover" is the only deterministic rule (no extra request). A track that
  appears **only** on a single/EP/compilation gets that publication's release group: there is
  no album to prefer, so its cover and name are the publication's.
- `artist.top_tracks` ("Popular tracks") is the artist's ranking by **real listen count**
  from ListenBrainz `popularity/top-recordings-for-artist`, which requires the token. Rows
  are deduplicated by recording MBID (ListenBrainz returns duplicate rows — 37 on
  Radiohead, some with a bogus count of 1), ranked by `total_listen_count` with the MBID
  as a stable tie-break, and capped at **50**: the section is the top of the ranking, not
  the whole catalogue. Covers come straight from the entry's
  `caa_release_mbid`/`release_mbid`, so no extra lookup is needed. The endpoint returns
  the whole list and ignores `offset`/`limit`, so the capped ranking is buffered in memory
  per artist (bounded to the last 8) and the contract's pagination is served from it.
  The section is **optional** in one direction only: signed out it raises `auth_required`
  (the ranking cannot be read anonymously, and the host turns that error into a sign-in
  prompt — an empty list would hide the section *and* the only invitation to log in), while
  a 404 from the popularity endpoint — no data for that artist — is `[]`, so the host hides
  the section instead of showing an error tile. A rejected token, an unreachable service or
  an unexpected payload stay errors.
- `artist.albums` ("Discography") covers **albums, EPs and singles**, ordered **newest
  release first**. One browse call cannot express that set: `release-group?type=album`
  silently left out every single and EP, so every release group of the artist is fetched
  (no `type`, pages of 100 up to the reported count) and the discography is filtered here.
  Kept: primary type `album`, `ep` or `single` with no secondary type other than
  `soundtrack` (an original work of the artist). Left out: live, compilation, remix, dj-mix,
  mixtape/street, demo, interview, spokenword, audiobook, audio drama, field recording and
  broadcast — they are editions or reissues of the records above, and used to flood the
  carousel (measured on Queen: 269 "albums" of which 130 compilations and 104 live). The
  secondary types are an allow-list, so a type MusicBrainz adds later is left out rather
  than silently widening the section. Cost is bounded by the artist, not by a cap: measured
  1–6 requests and 0,3–7,6 s cold for artists with 90–587 release groups, 0 requests warm.
  The order is computed on the filtered list: by `first-release-date` descending; a missing
  month or day counts as the end of its period (the same convention `select_release` uses);
  releases with no (or unparsable) date come last, ordered by title; ties break by title,
  then id, so the order is stable across pages. `total` is the **filtered** count (the host
  derives `hasMore` from it), and the sorted discography is buffered in memory per artist
  (bounded to the last 8, like Popular tracks) so scrolling does not refetch. A 404 from
  browse (an MBID MusicBrainz does not know) is an **empty discography**, not an error.
  `AlbumType` has no EP yet: an EP is reported as `AlbumType.ALBUM`
  (`# TODO(contract 8.0.0): AlbumType.EP`); singles are `AlbumType.SINGLE`.
- `artist.related` ("Fans Also Like") uses the ListenBrainz Labs similarity endpoint; each
  suggestion needs a MusicBrainz lookup, so the fan-out is capped by a 15 s budget and a
  partial page is returned rather than stalling the caller. It is a **visible section**, so
  a failed Labs call is raised as a **retryable error** (the host shows the retry box); a
  reachable service that knows no similar artist answers `[]`, and a 404 for an artist Labs
  has never seen is an empty page too — both legitimate empties (the section is hidden, not
  broken).
- Radios — `track.radio` and the synthetic `radio:artist:*` / `radio:tag:*` playlist ids
  (the Home **Mood Playlists**) — are **authenticated**: ListenBrainz `lb-radio` requires
  the token. Signed out, the plugin raises `auth_required` before any request, so the host
  shows the sign-in invitation instead of a raw 401. Their tracks are JSPF entries that
  reference the album only through `release_identifier` (a MusicBrainz release URL), which
  the parser reads, so covers come from the Cover Art Archive (about two thirds of
  `lb-radio` releases have one). The radio playlist itself carries no artwork (`images`
  empty) — a radio has none of its own; the host may build a mosaic from the tracks.
  The JSPF batch is resolved with an explicit `limit` equal to its size: `lb-radio`
  returns 28–50 entries while MusicBrainz defaults to 25, so without it a radio would be
  silently truncated. A seed with no listens makes `lb-radio` answer 400 ("Playlist does
  not have at least 1 recordings"): that is a legitimate empty (`[]`), not an error — the
  provider is reachable and simply has no radio for that track. Any other 400 stays an
  error.
  JSPF entries carry the credited names packed in `creator` (`"A feat. B"`) next to
  `artist_identifiers`: entries with several identifiers resolve each name from its
  MBID with one batched MusicBrainz search per playlist page (cached for the session),
  so the split works in every language; the local conjunction split stays as the
  fallback when the lookup fails or is partial, and a single identifier keeps the
  full name (a duo credited as one artist stays one entry).
- `search.tracks` weights the **title over the artist** (it is a song search; the Artists tab stays the way to an eponymous artist). One word sends `recording:(Q)^4 OR artist:(Q)`; several words send `recording:(t1 AND t2 AND …)^4 OR (t1 AND t2 AND …)` — every word must appear somewhere (title or artist), titles first — and fall back to the raw text when that matches nothing (so a typo still returns results). Lucene special chars are escaped before building the query. The returned page is re-ranked by a fixed rule (stable inside a tier): exact title first, then title containing the text, then title holding some words with the artist holding the rest, then everything else — so `vivo` opens with the tracks titled `Vivo` and `Vivo Fabri Fibra` with *Vivo* by Fabri Fibra. The rank is global over a per-query pool: the first request fetches up to 100 recordings (the most the provider gives at once), re-ranks them once, and every page (the tab, the scrolled pages, the ten tracks of `all()`) is sliced from that pool; past the pool it serves provider pages, re-ranked locally. The pool holds a bounded number of queries per session.
- `search.playlists` has no public provider to call: ListenBrainz exposes no playlist text
  search. It filters the **user's saved playlists** locally, case insensitively, over both
  `name` and `description`, then paginates the filtered list (`total` is the filtered
  count). Without a token the public `listenbrainz` account is used, so its curated
  playlists (Weekly Exploration / Weekly Jams) surface; `chips()` declares the category and
  `all()` includes up to five playlists. They carry no covers (`images` empty), so the host
  shows its fallback icon. Search follows the **uniform error policy**: a failed
  ListenBrainz call is a retryable error that fails `all()` too, exactly like a failed
  MusicBrainz call on the other categories.
- The **saved library** is three private ListenBrainz playlists (`__GYAWUN_ALBUMS__`,
  `__GYAWUN_ARTISTS__`, `__GYAWUN_PLAYLISTS__`) described under *Authentication*. The plugin
  treats them as the saved set: `save_album`/`save_artist`/`save_playlist` are **idempotent**
  (saving an id already there is a no-op, so a repeated tap cannot append a second row),
  `save_playlist` stores a **reference** to the other user's playlist instead of copying it
  (the id stays stable and the heart tracks the original), and `unsave_*` of an id that is not
  there is a **silent no-op**. `saved_playlists` is the user's own playlists plus those
  references resolved to the real documents, skipping a reference whose playlist has since
  disappeared. `playlist.save`/`unsave` go through this library; `playlist.delete_playlist`
  is a **real delete** (`playlist/<id>/delete`), independent of `unsave`. A **synthetic radio**
  (`radio:*`) cannot be saved — it is generated on every read, has no playlist document, and
  ListenBrainz rejects an item whose identifier is not a recording MBID — so saving one raises
  `unsupported`. Reads return the playlists as they are: duplicate rows a pre-idempotent
  library already has are **not** collapsed and are a manual cleanup, not something the read
  path hides. `is_public` (the host's visibility badge) is read from the JSPF `extension` on
  **every** path that builds a `Playlist` from a raw ListenBrainz document — the library list
  and *Created For You* included, not just `get_playlist`; a missing `extension` or a missing
  `public` key reads as private, which is ListenBrainz's default.
- `playlist.tracks` reads the JSPF entries ListenBrainz exports. ListenBrainz stores an
  added item as the **recording MBID alone** and fills title, creator and album from its own
  MusicBrainz replica when the playlist is exported, so an entry that replica does not know yet
  (a very recent release, for instance) comes back **bare**. Those rows are resolved here with
  **one batched MusicBrainz search per page** (`recording?query=rid:a OR rid:b…`, `limit` equal
  to the number of ids, `inc=artist-credits+releases+release-groups`, cached for the session),
  so the row shows its title and artists — and gains the album and cover it never had.
  Complete entries cost no request, and an id MusicBrainz does not know at all still reads as
  `Unknown Track` / `Unknown Artist`: a display fallback for missing data, never a rewrite.
  A lookup that fails after the client's own retries (429/5xx/transport) **raises** the
  matching typed error instead: under throttling the page fails with a retryable error (the
  app's error card offers *Retry*) rather than showing fake `Unknown` rows that an outage
  invented. The same applies to a 404 from the search endpoint, which answers 200 with zero
  rows for an unknown id, and to an anomalous response body (`transport_error`).
- `playlist.add_tracks` is **idempotent** and **reports what it changed**: it returns an
  `AddTracksResult { added, already_present }`. An id already in the playlist (or repeated
  within the batch) is not added again and is listed in `already_present`; `added` counts the
  new tracks actually sent to ListenBrainz, so adding a track that is already there is a
  successful no-op with `added: 0` and **no request**. The new tracks keep their order and the
  requested `position`. The outcome is returned only after the write succeeds, and a failure is
  a call-level error (one of the typed errors), never a partial result — the call is idempotent,
  so retrying it is safe. Each item carries **only the recording identifier**: ListenBrainz
  discards every other field of an added item (measured: a deliberately wrong title comes back
  as the provider's own) and resolves the metadata from its replica on export, so asking
  MusicBrainz here would spend one throttled request per track and add a failure mode to a
  write that does not need it. The trade-off is that a deliberate repetition of the same
  recording in the same playlist cannot be expressed through this API.

## Authentication

The flow is the state machine of the shared auth contract, driven by the host over the
`auth.*` calls:

- `status` → `AuthStatus(authenticated, account)` read from `auth.json`. It answers **"is a
  token stored, and whose"**, not "is the token still valid": validating on every call
  would put a `validate-token` request on the host's startup path (it asks at boot and
  after every plugin switch). A token revoked server-side therefore looks healthy until
  the first authenticated call, which fails with `auth_required` and, for
  `submit-listens`, carries the provider's own reason in the message (see below).
- `start` → `NeedsForm([token])` with form copy when no token is stored,
  `Authenticated(Account(id=<user>, display_name=<user>))` when there is one. `title` is
  "Connect to ListenBrainz", `message` is "Paste the personal token from your ListenBrainz
  profile." and the field's `help_url` is https://listenbrainz.org/profile/. This is
  **provider copy shown verbatim**: the host does not translate it. The call is
  idempotent — the runtime re-asks it while a step is pending, so it must not repeat side
  effects.
- `complete` validates the token against ListenBrainz `validate-token`; a valid one is
  stored and `Authenticated(Account(...))` is returned. A rejected token is a
  `Failed(code=auth_required)` outcome; a network failure is
  `Failed(code=transport_error, retryable=True)`.
- `logout` clears the stored credentials; `cancel` needs no rollback.

`auth.json` lives in the plugin's **data directory** (`AuthContext.data_dir`, a path of its
own in `/load_plugin` — it survives code updates and is removed only on uninstall), holds
`{"token": …, "user": …}` and is written mode `0600`. The user name is stored next to the
token so `status` can report the account with no network call; an `auth.json` that carries
only a token reports "authenticated" without an account rather than guessing one. The same
file is where `IUser` gets the token from: the runtime hands an `AuthContext` only to
`IAuth`, and this object keeps the refreshed copy in memory.

The token never reaches the host: the user types it into the host's form and it stays in
the plugin's own data directory. The account **name is cached, but the cache is keyed by
the token**: logging out and in as another user invalidates it automatically, so `me()`
and the `saved_*` calls cannot serve the previous account, while an unchanged token keeps
serving the cache with no `validate-token` call per request.

**Saved albums, artists and playlists** have no first-class MusicBrainz equivalent, so the
plugin maintains three private ListenBrainz playlists (`__GYAWUN_ALBUMS__`,
`__GYAWUN_ARTISTS__`, `__GYAWUN_PLAYLISTS__`), created on demand. Item identifiers keep the
old plugin's scheme so a library saved before the migration still matches; playlists are
stored by reference (the other user's id), not copied.

OAuth2 + PKCE (loopback redirect) is planned for providers that require it; this version
only prompts for the token.

## Listening history

`IListen.record(ListenEvent)` sends one listen to the account's ListenBrainz history with
`POST /1/submit-listens`. The event arrives typed and **already validated by the runtime**
(`kind`, a complete `Track`, `listened_at`), so the plugin maps it instead of re-validating
it:

- `playing_now` when a track starts, `single` when the play counts (the threshold is the
  app's decision, not the plugin's);
- `listened_at` — the **start** of the listen, in epoch seconds — only on `single`;
  ListenBrainz rejects it on `playing_now`, so the mapper never sends it there;
- `track_metadata.artist_name` is the credited names joined with `" & "`, `track_name` and
  `release_name` come from the track and its album;
- `additional_info` carries `duration_ms` when known, `recording_mbid` / `release_mbid` /
  `release_group_mbid` **only when the id is a UUID**, and `submission_client` + the plugin
  version.

`Track.id` is the plugin's opaque key: a MusicBrainz recording is an MBID, a track that
came from somewhere else carries the app's own id. A non-UUID id is therefore **left out**
rather than sent as a MusicBrainz one — ListenBrainz identifies a listen by artist and
title anyway and resolves the recording itself. The album id follows the same rule: the
plugin's `rg:<id>` form becomes `release_group_mbid`, a bare MBID becomes `release_mbid`,
anything else is omitted.

Policy:

- **No token, no request, no error.** A user who has not connected an account does not
  share a history; `auth_required` would surface an error for a feature they never asked
  for.
- **`playing_now` is best effort**: any typed provider failure is swallowed, so a hint can
  never break playback. **`single` propagates** the usual taxonomy (`rate_limited`,
  `transport_error`, `invalid_argument`, `auth_required`): the host reports the outcome in
  Settings, not with a snackbar.
- **A 401 on `submit-listens` carries the provider's reason.** ListenBrainz answers
  `{"code": 401, "error": "…"}`, and without that text a revoked token and an account the
  provider refuses (measured: an unverified email) are indistinguishable. The reason is
  collapsed to one line, capped at 200 characters and has the token stripped, then put in
  the `auth_required` message. An empty body keeps the old generic message. The app at
  `1.0.x` maps `auth_required` to a **fixed** string, so the reason reaches it but is only
  visible in its logs; showing it in the UI is an app change, not a plugin one.
- **No queue/outbox here, declared.** `listen.record` receives no `AuthContext`, so on this
  path the plugin has no data directory to persist a retry queue and a missed `single` is
  lost. The queue arrives with the independent `scrobbler` plugin type, which owns its
  contract and its data directory.

The harness does **not** probe `listen.record`, on purpose: it runs with the real token and
would record a real listen.

## Error policy and provider etiquette

- **Mandatory calls** fail with the correct typed error: `not_found`, `rate_limited`,
  `transport_error`, `auth_required`, `invalid_argument`.
- **Image enrichment distinguishes "absent" from "unavailable".** An artist without a
  Wikidata entity or without a Commons image has an **empty** `images` list — that is
  data, not a failure. A request that could not be *made* (timeout, 429, 5xx) is raised as
  the matching retryable SDK error so the host can retry; it is never cached, so a retry
  really re-queries. The rule is the same for every call site (search, detail, related,
  saved), so the behaviour is uniform and the app stays agnostic.
- **Degradation is decided by *where the data appears*, not by "is the call optional".**
  Enrichment *inside* a response that exists anyway (images, accessory fields) may degrade
  silently. The **primary content of a section the user sees** (e.g. "Fans Also Like")
  must fail with a typed error — `retryable` on a network cause — never an empty result:
  a reachable provider that has no data is a legitimate empty, an unreachable or anomalous
  one is an error. This is why `related()` propagates instead of using a best-effort
  helper, and why `playlist.tracks` raises when it cannot resolve a bare entry: the rows it
  would otherwise show are placeholders an outage made up, not data.
- **"There is none" is not an error.** A section the host hides when empty must answer
  `[]`, not raise: a 404 from the popularity endpoint, a 404 from the Labs similarity
  endpoint and a 404 from the release-group browse of an artist MusicBrainz does not know.
  Those are absences nobody can fix, so they must not turn into an error tile. The
  distinction is the one that matters: **missing credentials** (`auth_required`, e.g.
  `top_tracks` without a token) *is* fixable by the user and must surface — the host renders
  it as a sign-in prompt; **missing data** is silent. The rest of the library keeps
  requiring the token, and a *rejected* token (401/403) still raises `auth_required`, so the
  plugin never swallows a credential the host can repair. On `submit-listens` that error
  also carries the provider's explanation, so the failure is diagnosable from the host's
  own log instead of only from a packet capture.
- **Server etiquette is measured, not assumed.** One request per second per host
  (`musicbrainz.org`, `api`+`labs.api.listenbrainz.org`, `coverartarchive.org`);
  `X-RateLimit-Reset-In`/`Retry-After` drive the backoff, an exhausted budget
  (`Remaining: 0`) defers the next call, and a delay the budget cannot afford
  surfaces immediately as `rate_limited`. Connections are reused per host
  (stdlib keep-alive, ~0.1 s saved per request on desktop); the `User-Agent`
  carries the shipped version. Measured 09/10/2026: MusicBrainz 503s come from
  unthrottled bursts (never observed while throttled), ListenBrainz timeouts
  with zero bytes are server-side (identical over a fresh connection), and the
  budget headers above are sent by the providers on every response.
- **Artist images come from the Wikidata MediaWiki API**, not from SPARQL: two calls
  resolve a whole page (`haswbstatement:P434=…|…` maps ids to entities, `wbgetentities`
  reads `P18`), measured at ~1 s against 5–30 s for the equivalent SPARQL query — which
  timed out even on trivial queries. Resolved images and genuine misses are cached per
  session (`IMAGES_TIMEOUT = 5 s`).

## Testing

```bash
# 1. environment (Python 3.10+; the system python has no pip/pytest)
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

# 2. offline suite: HTTP is mocked, no network
.venv/bin/python -m pytest test/ -q

# 3. live suite: real MusicBrainz / ListenBrainz / Wikidata
.venv/bin/python -m pytest test/ -q -m live
```

`requirements-dev.txt` installs the platform SDK (`#subdirectory=python/sdk`) and the
`musicare-plugin-builder`.

`musicare_metadata_plugin_sdk.CONTRACT_VERSION` is the contract version of the metadata
domain: the manifest's `pluginSdkVersion` must equal it, and the offline suite fails on any
drift.

## Packaging and end-to-end verification

```bash
# build plugin.zip (validates the manifest, audits Pure-Python, writes the archive)
.venv/bin/musicare-build

# certify against the platform harness (Linux, or an Android device id).
# `weekly` matches the curated anonymous playlists; `radiohead` returns none for them,
# and the harness treats an empty expected method as a failure.
../musicare_plugin_sdk/dart/harness/test_metadata_plugin.sh linux \
  "$(realpath plugin.zip)" "weekly" \
  "manifest.repository,search.chips,search.tracks,search.albums,search.artists,search.playlists,album.getAlbum,artist.getArtist,track.getTrack,auth.status"
```

`musicare-build` comes from `musicare-plugin-builder` (a dev dependency; the metadata SDK
itself is provided by the host staging and is never vendored). It vendors `certifi` into
`plugin.zip`; `plugin.zip` is git-ignored and published as a GitHub release asset.
