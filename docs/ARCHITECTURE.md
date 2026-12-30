# Architecture

Status: the core API, registry, config, Context, HTTP client, secrets,
store, runner, envelopes, drop-ins, CLI, and read-only status server are
implemented, along with three built-in modules.

- `unifi_wifi` and `home_assistant` collect current readings and installed
  versions and read saved results.
- `security_watch` reads public security feeds and compares them with
  saved versions from the two house modules. It also flags selected
  exploited flaws and releases for Muse to read.

Home Assistant also collects recorded states over a requested window.
The conformance suite is implemented in `tests/conformance/`. The
`housesitter conformance` CLI command is **Planned**.

## 1. The kernel of purpose

Muse can already run commands on a Raspberry Pi through the Linux gadget
SDK. What it lacks is **good eyes on the house**: reliable, well-labelled
measurements of the physical and network world around the Pi. Housesitter
supplies them:

- **Muse decides** when to look, what it means, and what to recommend.
- **Housesitter gathers** measurements from local systems and facts from public
  security feeds. It shapes the data into documented fields, saves a local
  copy, and returns it.
- **A human acts today.** Housesitter's commands are read-only, and a
  person applies Muse's recommendations. **Planned** (D65). New skills
  will teach Muse to explore Home Assistant directly and make a change
  only with the owner's yes in chat for that specific change.

## 2. Pieces

```
 Muse (cloud VM)
   │  link.invoke "housesitter.unifi_wifi.snapshot" {"label": "before"}
   ▼
 musegadget service (SDK, on the Pi)                 /etc/musegadget/commands.d/
   │  exec ["/opt/housesitter/bin/housesitter", "invoke", "housesitter.unifi_wifi.snapshot"]
   │  params → stdin (JSON)            result ← stdout (JSON, ≤ 96 KiB)
   ▼
 housesitter core ── registry ── modules/unifi_wifi ── ctx.http (allow-listed GETs) ──▶ UniFi controller
   │                                     │
   │                                     └─ ctx.store.save() ──▶ ~/.local/share/housesitter/unifi_wifi/*.json (600)
   └─ envelope + size budget ──▶ stdout
```

### 2.1 How Muse reaches Housesitter

| Path | Use |
|------|-----|
| **Drop-in commands** (primary) | `housesitter install-commands` writes one SDK drop-in JSON file per command into `/etc/musegadget/commands.d/`. Muse sees them next to the built-ins, with their descriptions and parameters. After a `systemctl restart musegadget` they are callable. |
| **CLI via `system.run`** (fallback) | `housesitter invoke <command> --params '{...}'` prints the same envelope. This is useful before the drop-ins are installed, and for Muse to explore. |
| **`housesitter.describe`** | Returns the core setup guide, the list of installed modules, and each module's `SKILL.md`, so Muse gets its guidance from the device, versioned with the code. |
| **Paging via `get`** | A module can save full results and declare a paging command (often `get`). When output is truncated, `more` gives the next call. Paging handlers run through the same identifier policy. |

Housesitter does **not** use `musegadget send-user-msg` in v1. Muse
decides when to collect and when to look (rule 3), so pushing messages to
Muse would reverse that relationship. **[OPEN, D7]**

### 2.2 SDK constraints we design to

These come from the SDK's `commands.py`, `executor.py`, and README, as of
2026-11-04:

| Constraint (SDK source) | Consequence |
|------------|-------------|
| Command names match `[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+`, at most 64 characters. `system.`, `file.`, `device.`, `link.` are reserved (`commands.py:59-61`). | Commands are named `housesitter.<module_id>.<command>`. The registry and drop-in validator check the full length. |
| Drop-in keys are only `description`, `exec`, `required`, `optional`, `timeout_ms`. Each parameter spec must be **exactly** `{"type", "description"}`, with type one of `string`, `integer`, `number`, `boolean`, `object`, `array`. Undeclared params are silently dropped (`commands.py:62-160`). | The drop-in generator emits only `type` and `description`. The runner validates incoming values against richer `Param` constraints (enum, default, min/max, max length). Definitions are checked at construction, and `drop_in_description()` spells out constraints in text. The runner rejects unknown params that reach it, including through the CLI. |
| `timeout_ms` defaults to 30 s, maximum 600 s. | Each command declares its own timeout. The runner sets a self-deadline 3 s shorter. Each HTTP request's timeout is the smaller of its configured timeout and the time left. |
| Params arrive as one JSON object on stdin. A JSON object on stdout is the result. **On a non-zero exit, stdout is discarded** and Muse gets only `"<name> exited with <n>: <last stderr line, ≤ 500 chars>"` (`executor.py:242-245`). | The error code must travel in the stderr line: `housesitter: <module>: <code>: <plain reason>`, kept under 400 characters. The stdout error object exists for the CLI path only. |
| The output limit is checked on the **JSON-escaped** text: `len(json.dumps(stdout_text)) - 2 ≤ 96 KiB`. Every `"` becomes `\"`, and non-ASCII becomes `\uXXXX`. Over the limit, Muse gets `{"output": <cut text>, "truncated": true}`, which is broken JSON (`executor.py:249-256, 388-397`). | The core serialises compactly (`separators=(",", ":")`) and measures with the SDK's formula. The budget is 88 KiB by that measure (§5). |
| The commands dir and its files are checked only when the service runs as root: they must be root-owned and not group- or world-writable. Symlinked dirs and files are refused, as are files over 64 KiB. The dir is read once, at service start. | `install-commands` creates a missing dir root-owned 755, refuses a symlinked dir, writes real files (no symlinks), root-owned 644, each well under 64 KiB, and prints the restart step. Restarting kills any command Muse is running at that moment, so the tool warns about that. |
| Commands run as the run-as account, with no shell, and with an environment containing **only** `HOME`, `USER`, `LOGNAME`, `PATH`, `LANG` (`executor.py:188-196`). Up to 4 commands run at once. | Config is found at `$HOME/.config/housesitter/config.json`. `$HOUSESITTER_CONFIG` works only on the CLI and dev path. Saved-file names and store writes must be safe under concurrency (§6). |
| The run-as account may have sudo ("if it can use sudo, so can Muse"). | Housesitter never needs sudo at run time, so either choice works. The trade-off is documented (§8, D11). |

## 3. Core components

| Component | Responsibility |
|-----------|----------------|
| `core/cli.py` | Implements `--version`, `invoke`, `list`, `describe`, `doctor`, `dropins`, `install-commands`, `config-check`, and `serve` (§3.1). Keeps secrets out of the CLI's own output and routes `serve` before the guard and starts the process-wide output guard before loading the registry for other subcommands (§4). Writes CLI output through reserved real streams; nested module-command refusals discard output unless streams are injected. `conformance` is **Planned**. |
| `core/stdio.py` | Redirects fds 1/2 and all four Python stdout/stderr streams to one anonymous in-memory file (Linux `os.memfd_create`). Counts bytes by the shared write offset, without flushing or locking; a daemon thread truncates the file about every 100 ms to limit memory use when it can run. Reserves real streams for CLI output and seals fds 1/2 to `/dev/null` at production exit (§4, D26). |
| `core/registry.py` | Discovers built-in subpackages of `housesitter.modules`, each defining exactly one `Module` subclass with an id matching the package name. Third-party entry points in the `housesitter.modules` group must load a `Module` subclass whose id equals the entry-point name. Validates declarations (MODULES §3), records third-party status, sorts modules by id, and builds a read-only command table. The id `housesitter` is reserved for core commands. Duplicate ids or command names, invalid declarations, or any import/load failure stop the registry. |
| `core/config.py` | Loads `~/.config/housesitter/config.json` (or `$HOUSESITTER_CONFIG`), capped at 1 MiB. A missing file means defaults (`identifiers="full"`, retention 500) with no modules enabled. Validates the optional `housesitter.dashboard` settings ([Transparency page](TRANSPARENCY.md#server-and-rollout)). Rejects unknown top-level/core keys, unknown modules, and unknown keys in enabled module sections; validates values and applies defaults using each module's `Setting` declarations. A present module section defaults to enabled; disabled sections check only `enabled` and `retention`, ignoring other keys and values. Returns read-only config; the secrets directory is `<config dir>/secrets`. Errors name the key or file and problem, never the offending value. |
| `core/serve.py` | Serves the status overview, saved-result detail pages, and the packaged stylesheet. Accepts GET and HEAD, with a Host check and security headers ([Transparency page](TRANSPARENCY.md#server-and-rollout)). Never collects or writes. |
| `core/status.py` | Renders the overview from local settings, history and saved results. The detail page uses module `get` validation and the runner output policy with upstream access refused. |
| `core/context.py` | Implements `sdk.Context`: deeply read-only supplied config, secret reading, logging that redacts secrets read through the Context, UTC clock, remaining monotonic deadline, and allow-listed HTTP sessions. Passes the deadline on every request, maps 401/403 to `upstream_auth`, and records insecure-TLS warnings. The runner supplies the module's store, state and installed-versions reader. Using any of these without it attached raises `NotImplementedError` for a caller allowed to use it. |
| `core/secrets.py` | Reads a named secret from the file the config points to. Refuses a file with any group or world permission bits, or not owned by the current user. Symlinks are refused (`O_NOFOLLOW`, plus `O_NONBLOCK` so a FIFO cannot hang the open); every check — regular file, mode bits, owner — runs on the open file descriptor, so there is no stat→open window. Files over 64 KiB are refused. Exactly one trailing `\n` or `\r\n` is stripped. Returns the value without logging it. |
| `core/http.py` | The only network client, built on stdlib `http.client` and `ssl`. Each module gets one through `ctx.http(...)`, bound to one scheme, host, and port, and to the module's allow-list of methods, path patterns and optional hosts. Before name lookup or socket creation, each request must match the method, the normalised path by **`fullmatch`**, and any host on that entry. Every entry names a host or none do. A named host is an exact lowercase DNS name and requires HTTPS on port 443 with system certificate checks. The client refuses active TLS overrides at construction when hosts are named. Percent-escapes (`%`) and `..` segments are **always refused**, no matter what an entry's pattern would match; only a query string (`?...`) can be opted into, per entry, via `allow_query` (D15). Any other call raises `NotAllowed`, and its message never echoes the raw target. **Redirects are never followed**: a 3xx is **raised** as an `upstream_unexpected` error, with the numeric status kept on the error's `status` attribute so callers such as flavour detection can tell a redirect apart without reading headers (D15). Statuses that ask the caller to go elsewhere (301, 302, 303, 305, 307, 308) report `unexpected redirect (status N)`; other 3xx codes (300, 304) report `unexpected status (status N)`. TLS supports system verification, a CA file (with an optional `server_hostname` for IP hosts), or a pinned SHA-256 leaf fingerprint. The pin is checked right after the handshake, **before any request bytes are sent**. TLS options with the `http` scheme are rejected at construction. `insecure` must be explicit. Caller-supplied `Host` and `Content-Length` headers are refused. Cookies and CSRF tokens are kept in memory only. Bodies are capped at 8 MiB. Every `Content-Length` header is validated, chunked responses included: decimal and non-negative, at most 18 characters, one value per header line, with every repeated header agreeing, and equal to the length `http.client` itself parsed. A `Transfer-Encoding`, if present, must be a single header that `http.client` actually decoded as chunked (exactly `chunked`, any case, no padding). A body shorter or longer than the framing declares is `upstream_unexpected`, never a short or padded success. The deadline is a **total bound**: `ctx.deadline` arrives as `deadline_s`, and connect, handshake, send, headers, and body share it. Two lines of defence enforce it: every stage waits at most the smaller of its configured timeout and the time left, and a watchdog timer shuts the live socket down when the deadline passes, waking whatever `http.client` call is blocked inside a drip — per-call socket timeouts alone cannot bound one, because a single `read` loops `recv` internally. The watchdog holds a `dup` of the request's own socket, fires once, and is cancelled and joined before the request returns, so it can neither touch an unrelated socket nor leave a thread behind; a failure after it fired maps to `timeout`. |
| `core/store.py` | Per-module JSON storage (§3.3), exposed through `ctx.store`. Lazy directories, atomic writes, newest-first listing, id-only loading, and count-based retention. |
| `core/state.py` | One private JSON state file per module, exposed through `ctx.state` (§3.3.1). Reads take no lock. Edits hold an exclusive lock and replace the file atomically. |
| `core/installed.py` | Supplies `ctx.installed()` for modules that opt in. Reads the newest local `versions` save of each other enabled module with a `versions` command and returns checked copies of the version rows. |
| `core/envelope.py` | Builds success and error envelopes, measures the size budget (§5), and sanitises strings. The runner applies the output policy. |
| `core/dropins.py` | Generates one SDK drop-in per registered module command plus each core command, and validates the SDK rules (§2.2). Generation and installation run unprivileged except for the individual `sudo install` calls (§3.1). |
| `sdk.py` | The **public module API**. It is the only thing modules import from Housesitter. See [MODULES.md](MODULES.md). |

### 3.1 CLI and drop-ins

| Command | Output and behaviour |
|---------|----------------------|
| `--version` | Prints the package version. With a build stamp, adds the first 12 commit digits in parentheses, followed by `, modified` inside the parentheses if tracked files differed from the commit at install time. |
| `invoke <full name> [--params JSON]` | One compact JSON envelope on stdout. Params come from `--params` when supplied, otherwise stdin; blank input means `{}`. An interactive terminal stdin is not read and also means `{}`. A failed stdin read gives `bad_params`, "cannot read params from stdin". Failure exits 1 and prints the error line last on stderr. |
| `list [--json]` | Sorted commands, including disabled modules and core commands. Text is tab-separated name, status (`enabled`, `disabled`, or `core`), and first sentence of the description. `--json` returns an array of `{name, status, description}`. |
| `describe` | Same as `invoke housesitter.describe` (§3.2). |
| `doctor [--check]` | Same as `invoke housesitter.doctor`, with `{"check": true}` when requested (§3.2). |
| `serve` | Runs the read-only status server in the foreground, with no flags or Muse drop-in. Ctrl-C exits 0; startup errors exit 2 ([Transparency page](TRANSPARENCY.md#server-and-rollout)). |
| `config-check` | Loads and validates config. Prints `config ok: <path>`, then `<module id>: enabled` or `disabled` per module. Invalid config exits 1 with a `config_invalid` stderr line. |
| `dropins --out DIR [--exec PATH]` | Writes each mode-644 JSON file through an unpredictable temporary file created with `O_EXCL`, then renames it over the destination; a destination symlink is replaced, not followed. Prints sorted filenames. Creates a missing output directory with mode 755. |
| `dropins --print [--exec PATH]` | Prints one JSON object mapping filenames to content objects; writes no files. |
| `install-commands [--exec PATH] [--commands-dir DIR] [--dry-run]` | Generates files in a temporary directory and copies each with `sudo install -o root -g root -m 644`. Destination defaults to `/etc/musegadget/commands.d/`. The SDK never creates that directory, so a missing one is created first with `sudo install -d -o root -g root -m 755`. A symlink or non-directory at that path is refused. |

Without `--exec`, generation uses the resolved `sys.argv[0]` only if its
basename is `housesitter`; other entry paths, including `python -m`, need
an explicit path. The path must be absolute, normalised, and free of
whitespace and control characters.

`generate` returns `{filename: content}`. Each file contains
`description`, `exec: [PATH, "invoke", FULL_NAME]`, `required`, `optional`,
and `timeout_ms`. Parameter specs contain only `type` and `description`;
constraints are appended to the description. Files use compact, sorted
JSON with a trailing newline. `validate` checks names and reserved
prefixes, allowed keys, non-blank descriptions, a non-empty string argv
starting with an absolute path, valid parameter names and exact specs,
no required/optional overlap, and timeout bounds of 1..600000 ms.
Housesitter's `Command` declarations require at least 5000 ms.

Each file is limited to 64 KiB. Generation also limits the sum of
serialised UTF-8 file bytes to 88 KiB, Housesitter's share of the SDK's
256 KiB `link.register` message. The SDK silently skips commands that
do not fit that message.

`install-commands` refuses to run as root. `--dry-run` prints the proposed
copies and any retired `housesitter.note.json` drop-in it would remove,
without running sudo. A real run prints `installed <name>` for each drop-in
and reports removal of the retired file if present. Both modes warn about
other stale `housesitter.*.json` files and leave them in place. By default
they print the musegadget restart command and warning.
`--no-restart-hint` suppresses both lines. The command never restarts the service.

### 3.2 Core commands

The core commands run through the runner and return envelopes with module
`housesitter` and schemas `housesitter.describe/1` and `housesitter.doctor/1`.

`describe` returns `data.modules`, `data.core_commands`, and `data.setup_skill`.
`setup_skill` contains the text of the packaged `core/SKILL.md` even
when no module is enabled. It is null with an envelope warning if the
guide is missing or over 32 KiB. The schema remains `housesitter.describe/1`.
Each module has
`id`, `title`, `version`, `third_party`, `enabled`, `reads_installed`,
`http_allow`, `skill`, and `commands`. The boolean `reads_installed`
shows whether the module can call `ctx.installed()`. Each `http_allow[]`
entry has a string `method`, a string `pattern` for the path, and a
`host` that is a string or null.
Each command has `name`, `description`, `required`, `optional`, and
`timeout_ms`. `required` and `optional` are lists sorted by parameter name,
each entry shaped as `{name, type, description}` with a constraint-bearing
description. `skill` contains the packaged guide text, or null with an
envelope warning if the guide is missing, invalidly named, or over 32 KiB.
Each guide read requests at most 32 KiB + 1 bytes.

`doctor` reports findings in these `data` fields:

| Field | Shape and meaning |
|-------|-------------------|
| `build` | `{commit, dirty}`. The installer stamps the full 40-digit Git commit and a boolean that indicates whether tracked files differed from it at install time. Both fields are null without a valid stamp. Build information never counts toward `problems`. |
| `config` | `{path, ok, problem, exists}`. Config has already passed the loader. |
| `secrets` | `{dir, ok, problem, exists, files}`; each file has `{name, ok, problem}`. Checks file type, owner, and permissions without reading secret contents. |
| `data_dir` | `{path, ok, problem, exists}` for the data root: directory type, no symlink, current owner, mode 700. |
| `dropins` | `{dir, files}`; each expected file has `{name, installed, matches, root_owned_644, problem}`. Compares exact generated bytes using the installed exec path. Stale files are not included. |
| `sudo` | `{in_sudo_group}`: membership in `sudo`, `wheel`, or `admin`, using group lookup without a subprocess. This is information, not a test of sudo permissions. |
| `modules` | Entries `{id, enabled, check, problem, tls}`. `check` is null unless requested for an enabled module; then it is the list returned by `Module.check(ctx)`. Failures put a stable error code in `problem`. If the check ran without failing and any line, as the module returned it, starts exactly with `problem: `, `problem` is `check_problem`; the first such line is kept even past the 20-line cap. `tls` is `[]` unless the check ran; then it has one entry per distinct HTTPS peer the check actually connected to (at most 4), whether or not the check passed: `{port, fingerprint_sha256, pinned, pin_matches, problem}`. |
| `problems` | Count of failed findings, including missing expected drop-ins and failed module checks (a `check_problem` counts once). Sudo membership and `tls` findings are not problems: a TLS failure already fails the module check. |

Home paths in config, secrets, and data-root findings use `~`. A missing
config file, secrets directory, or data root is not a problem. Module
check strings are sanitised, capped at 200 characters, and limited to 20
non-empty entries. Findings do not make doctor fail; config/registry
loading, handler timeout, and output limits can still fail the invocation.
`Module.check` receives a read-only store: `list` and `load` work without
creating directories or changing modes. `save` fails with `config_invalid`,
"doctor checks are read-only". Exceptions from `Module.check` set that
module's `problem` to a stable code: command, HTTP, and store errors keep
their codes, disallowed HTTP calls become `not_allowed`, secret-read
failures become `secret_unreadable`, and other exceptions become
`upstream_unexpected`. Exception text is not returned.

Each `tls` entry comes from a core TLS handshake made after the check
returns or fails (`core/http.py`, `presented_certificate_sha256`). The core
client records a peer only once an allow-listed request has opened its TCP
connection, so a request the allow-list refused adds nothing. Peers are
recorded as bounded metadata (at most 16 per check), and only for doctor's
check context. A peer is its address, port, IPv6 scope and the SNI name
TLS actually puts on the wire: IDNA-encoded, and none for a bare IP
address, as CPython does. Two spellings of one name or address are one
peer, so
sessions with different pins to one peer share one handshake; the first pin
seen is used for `pin_matches`. The handshake is a second connection to the numeric address,
port and IPv6 interface that the check's connection reached, so no name
lookup runs. It sends the same SNI name as the session, does not
verify the certificate, and sends **no application bytes**: no HTTP
request, path, header, cookie, or credential. One hard deadline, enforced by
the request watchdog, covers connect and handshake: at most 10 s and never
past doctor's shared deadline.

Every module check and probe in one doctor run shares a single deadline,
doctor's own command deadline less 2 s kept back for building the report.
A module whose turn comes after that deadline reports `timeout` without
running its check. Warnings a check's context raises, such as
`tls.insecure`, appear in doctor's `warnings`, whether the check passed or
failed.
`fingerprint_sha256` is the leaf certificate's SHA-256 as colon-separated
uppercase hex, or null. It is an identifier, so it is left out under
`identifiers: "none"`. `pinned` says whether config pins a fingerprint.
`pin_matches` compares the two, and is null without a pin or a fingerprint.
`problem` is a stable code (`timeout`, `upstream_unreachable`,
`upstream_tls`, `upstream_unexpected`) or null. The fingerprint is the
certificate seen on that second handshake. If one address fronts several
TLS servers, or the certificate changes between the two connections, it can
differ from what the check saw. An unverified handshake does not
authenticate the console. Comparing the result with a fingerprint from
the console is an optional check (D57). A plain-HTTP session has no entry.

Installed drop-in reads use non-blocking, no-follow opens and accept only
regular files. They read at most 64 KiB + 1 bytes, so a huge file is never
loaded whole. Oversized files get the problem
"file is larger than 64 KiB".

### 3.3 Store

Data lives at `$HOME/.local/share/housesitter/<module_id>/`. The data root
and module directory are created lazily on the first save, with mode 700;
`list` and `load` never create directories or change modes. Symlinked and
foreign-owned roots or module directories are refused. Saves tighten both
the data root and module directory to 700 when they have extra permission
bits.

`save(kind, obj, label=None)` writes compact JSON to a mode-600 temporary
file, flushes it to disk, then hard-links it to the final name and removes
the temporary file. Name collisions retry with another suffix, up to 16
attempts; an existing result is never overwritten. Ids have the form
`<kind>_<YYYYMMDDTHHMMSSZ>_<4 lowercase hex>`, without `.json`.
The timestamp is the save time in UTC, always zero-padded to 16 characters.
The object itself supplies the `collected_at` and `label` metadata used by
listing; the separate `label` argument does not add metadata. After linking
the final file, opening, fsyncing, and closing the module directory are all
best effort. A failure in any of these steps does not fail a save whose
file is already linked.

Retention counts saved files across all kinds within each module. After
each save, the store selects the oldest files beyond `retention` by filename
timestamp, with id as a tie-breaker. It skips the newest file of each kind
and the file it just wrote. It selects no replacements for those files.
The directory can therefore hold up to `retention` plus the number of
kinds after a successful prune. This keeps the newest `versions` save
through frequent snapshots.

A save's own prune preserves the file it just wrote, even if the clock
steps back or the file sorts before another save in the same second. A
concurrent or later save can still prune that file if it is outside
retention and a newer file of its kind exists. With retention 1 and
overlapping saves of the same kind, one of the returned ids may therefore
fail to load. Only store-shaped `*.json` names are candidates. Deletion
is best effort. The default is 500, overridden by `modules.<id>.retention`.
A value of 0 keeps everything (D6, D40, D60).
After a save, cleanup also removes regular `.tmp-*.json` leftovers whose
modification time is more than one hour before the save time. This is best
effort and skips symlinks and non-regular files.

`list(kind, offset=0, limit=20)` returns `StorePage(total, items)`, newest
first, with id as a tie-breaker. Offset is non-negative and limit is
1..100. Each item contains id, kind, and optional collected-at/label
strings read from the file. Collected-at text must have the exact shape
`YYYY-MM-DDTHH:MM:SSZ` (calendar validity is not checked), and labels are
limited to 200 characters, matching `StoredItem` validation. Damaged
metadata becomes null per field; an unreadable or corrupt file still
lists with both values null. Store file opens use `O_NONBLOCK` and
`O_NOFOLLOW`; reads check the open descriptor is a regular file, while
saves create a new file exclusively with `O_EXCL`.
`load(id)` accepts only store-shaped ids, caps reads at 32 MiB, and requires
a JSON object. Invalid, missing, unreadable, oversized, or corrupt results
raise `not_found`; unsafe directories and failed writes raise
`config_invalid`. Reasons never contain file contents.

#### 3.3.1 Module state

Each module can keep one JSON object in `state.json` in its data directory.
The file is written with mode 600 and is outside saved-result retention.
`ctx.state.load()` returns the object or `None` if no file exists. It
takes no lock and makes no filesystem changes.

`ctx.state.edit()` locks a separate `.state.lock` file, then loads the
object or starts with an empty one. On a clean exit it flushes the new
document to disk and replaces the file atomically. If the block raises,
the old file stays. Lock acquisition waits up to 5 seconds, bounded by the
command deadline, and reports `timeout` if it cannot acquire the lock.
Make HTTP requests before the edit block.

The file is capped at 4 MiB. It must be a regular file owned by the
current user, with no group or world permissions. Invalid JSON, unsafe
files, and oversized files are damage. Reads and edits report
`config_invalid` for damage and leave the file in place. The owner can move
it aside to start over. Doctor and the status page can load state only.

### 3.4 Runner

1. Resolve the full command name, load config, and reject disabled modules.
2. Parse at most 1 MiB of UTF-8 JSON params. Reject non-objects, unknown
   keys, missing or null required params, wrong types, non-finite numbers,
   enum violations, numeric bounds, and string length violations as
   `bad_params`. Booleans do not count as numbers. Null optional params
   count as absent; non-null defaults fill absent optionals.
3. Build a Context with the module's store and a self-deadline measured
   from invocation start: command timeout minus 3 seconds.
4. Call the handler in a worker thread and wait until that deadline
   (a module holding the GIL can delay the timeout response; §4).
   An overrun returns `timeout`; the CLI flushes the error envelope and
   stderr line, then seals fds 1/2 to `/dev/null` before `os._exit`
   if the worker is still alive (in-process callers restore instead).
   `CommandError`, `UpstreamError`, and store errors retain their stable
   codes; `NotAllowed` becomes `not_allowed`. Unexpected exceptions and
   non-`Result` returns become `upstream_unexpected`, without exception text.
5. Use `runner.prepare_output()` (shared with the saved-result detail page) to sanitise
   the label (at most 200 characters), combine handler and Context warnings, and sanitise declared untrusted fields in data, source, and
   compact data. With the CLI guard active, sample its byte count after a
   valid handler result returns. The count is the sink's shared write offset,
   read without flushing module streams or taking a lock; text left in a
   module's own buffer is not counted. A non-zero count is passed to
   `prepare_output()` via `leading_warnings` as the first warning:
   "The module wrote N bytes to stdout or stderr outside its result;
   Housesitter discarded them." The count includes import-time output
   since the guard started. This warning survives the 20-warning cap and
   counts toward the 88 KiB budget before size fitting. Warnings are capped
   at 200 characters each, de-duplicated,
   and limited to 20; on overflow the last says how many more were omitted.
6. In `prepare_output()`, apply identifier policy, drop undeclared keys,
   and check declared types in data, source, and compact data (MODULES §2). A mismatch becomes
   `upstream_unexpected` and names the field path.
7. Fit the envelope to the budget: full data, then compact data, then
   truncation in `Paging.lists` order (§5). When `Result.save` is set, use
   a stand-in saved id of the same length as the real one. Store ids are
   ASCII (`<kind>_YYYYMMDDTHHMMSSZ_xxxx`), so the measured size is identical.
   Projection or fitting failures, including unfetchable paging and
   no-progress continuations, fail without saving.
8. Only after all checks pass, save the sanitised full result if
   `Result.save` is set, then build the envelope with the real id. The
   saved file preserves identifiers and undeclared keys from before
   projection, even when output is compacted or truncated.
9. Return the envelope. On success the runner records the sampled count in
   `Outcome.stray_bytes`; the CLI reuses it so the envelope warning and
   stderr log report the same number. On failure and timeout paths the CLI
   samples the guard itself. For a non-zero count it prints
   `housesitter: <module>: log: the module wrote N bytes outside its result; discarded`
   on stderr.
   On failure the CLI prints the stable error line after that log line,
   keeping the error line last on stderr (§4). Records under the
   `housesitter` logger never
   fall through to Python's last-resort stderr handler, so late worker logs
   after a timeout do not displace the final error line.

Run history (D49, [TRANSPARENCY.md](TRANSPARENCY.md#run-history)): for a
module command declared with `collects=True`, the runner records a start in
`<module data dir>/activity.json` right after it confirms the module is
enabled, then the finish with the final outcome on every return path. A
failed start write never fails the run: a success envelope carries "Run
history could not be written." (counted in the budget before fitting), and
an error prints that sentence on stderr before the error line.
`doctor --check` and the equivalent `invoke housesitter.doctor` call
record to `<data root>/housesitter/activity.json` once the parameters
validate. They use the same warning if the start write fails. Other
core commands and non-collecting module commands leave no run record.

Unsafe data directories or disabled modules produce `config_invalid`.
Unknown commands produce `not_found`; the name is echoed only if it
matches the dotted command-name syntax and is at most 64 characters.

## 4. Output envelope

The command output contract is exactly one JSON object on stdout.
Conformance fails output captured during command execution through
`sys.stdout`/`sys.stderr` or file descriptors 1 and 2. This covers `print()`,
`os.write(1/2, …)`, and writes through `sys.__stdout__`/`sys.__stderr__` or
earlier stream references when they reach those descriptors during the run.
Both streams are scanned for planted values. Import-time output, output
from threads that outlive the command, and buffered output reaching the
descriptors only after return are outside harness capture (MODULES §4).
The harness calls `run_command` directly without the CLI guard, so stray
output still fails conformance.

In production, the CLI starts a process-wide guard after argument parsing
and before loading the module registry, except for `serve`. The status
server is routed immediately after parsing: it starts no guard, changes no
SIGINT handling, arms no final-delivery watchdog, and uses neither sealing
nor `os._exit`. Its request logs reach real stderr (the systemd journal).
The detail page calls a module's `get` handler with a read-only context.
Import-time output while loading the registry reaches its console (D26).

For guarded subcommands, the guard flushes the original Python
streams once, duplicates fds 1/2 as reserved real streams, and redirects
fds 1/2, `sys.stdout`, `sys.stderr`, `sys.__stdout__`, and `sys.__stderr__`
into one anonymous in-memory file (`os.memfd_create`, Linux only). The
Python sink writers are unbuffered and write through. All sink descriptors
share one write offset. The memfd is reopened once through
`/proc/self/fd/<n>` to make shared position updates atomic; the raw memfd
would undercount concurrent writes. Writes cannot block waiting for a
reader, even when a C writer holds the GIL. A daemon trim thread owns a
private duplicate of the sink and truncates it about every 100 ms without
moving that offset.
Before each truncate it clears `O_APPEND` on the shared file description,
which narrows but does not close an append-mode gap: if something switches
fd 1 or 2 to append mode after a trim, the count can be too low. The byte
count is otherwise exact, including with concurrent writers. Jon accepted
this limit on 2026-11-09 (D26). A module holding
the GIL can delay both trimming and the runner's timeout response; memory can grow
and the command can overrun until the writer releases the GIL. The timeout
limitation predates the guard. The count reads the shared offset without
flushing module streams or taking a lock; text left in a module's own buffer at
exit is not counted. Captured text is never logged or deliberately written
to disk, but memfd pages can be swapped like other process memory (D26).
All guard fds are above 2 and each has one owner, so cleanup closes each
once; a closed fd 0 reads as empty input, so `invoke` without `--params`
gets `{}`. Only the byte count is reported (§3.4). All guarded CLI
output, including envelopes, error lines, logs, list, config-check,
dropins, and install-commands output, uses the reserved streams;
`sudo install` children receive the reserved fds explicitly. Argument
parser output and help without a subcommand precede the guard. An unknown
subcommand reached after guard startup reports usage and its error to the
reserved real stderr and returns 2 internally (production sealing exits 1).
If guard startup raises `OSError` or `RuntimeError` (including missing or failed
`memfd_create` or a failed `/proc/self/fd` reopen; there is no non-Linux
fallback), `invoke`, `describe`, and `doctor` refuse without loading the registry or running a handler. Stdout
gets `{"ok":false,"error":{"code":"upstream_unexpected","message":"cannot protect command output"}}`,
the last stderr line is
`housesitter: housesitter: upstream_unexpected: cannot protect command output`,
and production arms the final-delivery watchdog before these writes, then
calls `os._exit(1)`. In-process callers return 1. Other subcommands except
`serve` continue unguarded after
`housesitter: housesitter: log: output guard unavailable; continuing without it`
on stderr; they arm no watchdog and exit normally, so slow work such as a
`sudo` password prompt can finish. The same rules apply to a nested `cli.main()` while a guard is
already active. A nested refusal uses injected streams where supplied
and discards its envelope or error line where no stream was injected, so
it cannot add a second JSON document to the outer command's output. Other
nested subcommands use injected streams or the outer guard's reserved
real streams. Nested calls without an explicit `seal=True` never arm the
final-delivery watchdog: it would end the outer process while the outer
handler is still running.

In production (seal mode), right after the guard starts, the CLI sets
SIGINT to the operating system's default action on the main thread. Like
SIGTERM, an interrupt then ends the process immediately by signal with a
nonzero status, without Python shutdown; bytes already delivered stay
delivered. Setting the signal action is best-effort; in-process restore
mode leaves signal handling unchanged.

Before attempting its first stdout write, the CLI marks stdout output as
started. A later failure never appends a replacement error envelope, even
if only part of the first one was delivered. Stderr lines do not mark
stdout as started and do not prevent a replacement envelope. After stdout
starts, failure best-effort writes only the fixed stderr line below and
exits 1.

Just before the first CLI output write to stdout or stderr, after sudo,
file, network, and handler work, production starts a five-second
final-delivery watchdog (`_SEAL_WATCHDOG_S`). The unexpected-failure path
arms it too. Timeout delivery uses the same timer; a production guard-down
refusal arms it as described above. If the process is still alive
when it fires, it calls `os._exit(1)`, bounding delivery and sealing when a
stdout or stderr reader stops reading. A live reader too slow to finish
within five seconds is also cut off with exit 1; this is an accepted limit
(D26). Timer startup is best-effort. On guarded paths it is not armed while
a handler runs.

At production exit `seal()` signals the trim thread to stop and waits up
to five seconds for it. It flushes and closes only the core-owned reserved
real streams, closes saved fds and the core sink fd, and points fds 1/2 at
`/dev/null`. It never flushes, closes, or replaces any of the four Python
stdout/stderr streams or the sink wrappers: a module can make their flush
hang. The trim thread closes its own private duplicate when it stops.
After sealing, normal success and failure returns from the guarded CLI
end with `os._exit(0)` only when the command succeeded and the reserved
real streams flushed and closed completely; otherwise they exit 1. A failed
or interrupted flush best-effort writes the fixed line
`housesitter: housesitter: upstream_unexpected: the command failed unexpectedly`
to the reserved real stderr. Timeout and unexpected-failure paths pass the
same fixed line to `seal()` for a failed final flush. The timeout path also
seals and hard-exits 1. This skips
interpreter shutdown, which would flush module-reachable streams, so
handler-started threads cannot keep the process alive and module `atexit`
hooks do not run. Any exception escaping the guarded CLI body, including
`SystemExit` with any code, `KeyboardInterrupt`, or a broken pipe on stdout,
best-effort writes the matching error envelope (`ok: false`, error code
`upstream_unexpected`, message "the command failed unexpectedly") to the
reserved real stdout for `invoke`, `describe`, and `doctor` only if stdout
output has not started, then the fixed stderr line above, then seals and calls
`os._exit(1)`. No exception text is used. `KeyboardInterrupt` here means an
exception raised by code; production SIGINT uses the signal policy above.
Paths finishing before guard startup (`--help`, `--version`, argument
parser errors, and help without a subcommand) exit normally. Writes after
the warning count is sampled are discarded without adding an envelope
warning. Injecting stdout or stderr into `cli.main()` defaults to restoring
all four original Python streams and fds 1/2 and returning normally for
in-process use (a live timed-out worker still invokes the exit callback).
Escaping exceptions are re-raised after restoring in this mode.
Its `seal` argument can override that choice.

Child processes that inherit fds 1/2 keep writing to the sink after
Housesitter exits, with no trimming. Modules cannot spawn processes under
the import lint; core's `sudo install` children receive the real fds.

This is a guard rail, not a sandbox: a hostile module could discover the
reserved fds (for example through `/proc/self/fd`) and write directly to
them. Interpreter fatal errors written to fd 2 are also discarded. Core
code must use only the reserved streams while the guard is active (D26).

Example envelope:

```json
{
  "ok": true,
  "schema": "housesitter.unifi_wifi.snapshot/2",
  "module": "unifi_wifi",
  "module_version": "0.1.0",
  "housesitter_version": "0.1.0",
  "collected_at": "2026-11-04T15:15:00Z",
  "source": { "kind": "unifi", "flavor": "unifi_os", "controller_version": "9.0.114", "site": "default" },
  "label": "before: IoT 5 GHz on",
  "data": { "…": "module-defined, documented in docs/modules/<id>.md" },
  "warnings": ["TLS verification disabled by config (unifi_wifi.tls.insecure)"],
  "truncated": false,
  "saved": "snapshot_20261104T151500Z_3fa1",
  "more": null
}
```

- `schema` is versioned. A breaking change to `data` bumps it and is
  recorded in the module spec.
- `collected_at` is the time the data was observed, not the time it was
  returned. If the upstream system reports its own observation time, the
  module puts it in `source`.
- `warnings` are plain-language facts about data quality or configuration.
  They are not analysis.
- On failure the process exits non-zero. Stderr's **last** line is
  `housesitter: <module>: <code>: <plain reason>`, under 400 characters. It
  contains no secrets, no URLs with credentials, no stack traces, and **no
  upstream-supplied text** (e.g. a controller's error message), because
  that text is untrusted. This line is all Muse sees through the SDK
  (§2.2). Stdout also gets `{"ok": false, "error": {"code": "…", "message":
  "…"}}` for CLI callers.
- Login failures (`upstream_auth`) are never retried. Every login attempt is
  logged by the controller, and repeated failures can lock the account.

Envelope and saved-file serialisation refuse NaN and Infinity. Neither can
reach stdout or a saved file; the command fails with `upstream_unexpected`.
An invalid envelope reports "the result is not valid JSON".

Stable error codes: `config_invalid`, `secret_unreadable`, `upstream_auth`,
`upstream_unreachable`, `upstream_tls`, `upstream_unexpected`, `not_allowed`,
`timeout`, `bad_params`, `not_found`.

## 5. Size budget and paging

- The envelope is serialised compactly and measured with the SDK's own
  formula, `len(json.dumps(text)) - 2`. That measure must be ≤ **88 KiB**,
  leaving headroom under the SDK's 96 KiB cut. Conformance measures the
  serialised envelope on every case and follow-up page. Separate checks
  reject captured stray output within the limits in §4.
- If full data does not fit, the runner tries `Result.compact`. A fitting
  compact form still has `truncated: false` and `more: null`.
- If that does not fit, it cuts top-level lists from the end in
  `Paging.lists` order, starting from compact data if supplied. It keeps
  as much of the first list as fits; only after emptying it does it shrink
  the next. It sets `truncated: true`.
- `more` has this shape (the placeholders below describe values):

  ```text
  {
    "command": "housesitter.<module>.<paging command>",
    "params": {
      ...Paging.params,
      "id": <saved id, otherwise Paging.params["id"]>,
      "section": <first truncated list>,
      "offset": <Paging.start for that section, default 0, plus items kept>
    },
    "remaining": {<each truncated list>: <items cut>}
  }
  ```

  `params` is the exact call to replay. `Paging.params` rejects `section`,
  `offset`, and `remaining` at construction; `id` is allowed. The runner
  sets `section` and `offset`, and overwrites `id` when saved; `remaining`
  sits beside `params`.
  Before returning truncated output, the runner checks that
  `housesitter.<module>.<paging command>` exists and declares `section`
  (string), `offset` (integer), and `id` (string), as required or optional
  params. The replay must have a non-empty string `id`. If these checks
  fail, the command fails with `upstream_unexpected`, "the module's paging
  cannot fetch the rest of this result". Other replay params and parameter
  constraints are not checked at this stage; authors must make the call
  replayable. Core-command targets instead use `housesitter.<command>`
  and are validated against the core command table.
- With paging lists present, if the smallest envelope still exceeds the
  budget, the command fails
  with `upstream_unexpected`, "the result is too large even with paging: the part that cannot be paged is <N> bytes; the output limit is 90112 bytes".
  The smallest envelope uses compact data if supplied, otherwise full
  data, with every paging list emptied, the saved id when applicable,
  `truncated: true`, and the `more` object it would carry. `<N>` is its
  size by `len(json.dumps(text)) - 2`; 90112 bytes is 88 KiB. Only the
  measured number is inserted, never module or upstream text. Without
  paging, or if none of the declared paging lists is present as a list,
  a result that does not fit fails with `upstream_unexpected`, "the result
  is too large for the output limit".
- A continuation has an entry in `Paging.start` for the section named by
  `more`. If it keeps zero items of that section while items remain, it
  fails with `upstream_unexpected`, "one item in <section> is larger than the output limit".
  `<section>` is the declared paging list name. Its `more.params.offset`
  would equal the start offset, replaying the same page forever. A page
  without a start entry for that section counts as a first page and may
  keep zero items, as when a snapshot's `more` is
  `get section=clients offset=0`. The runner also refuses a truncated result
  whose `more` would replay the current call exactly: the same command and
  equal params. The runner first converts `more.params` to the JSON a client
  would receive (a tuple becomes an array and a non-string key becomes a
  string), then validates that wire form against the paging command, filling
  in defaults, then compares it with the current call's validated params by
  exact JSON equality (`true` and `1` are not equal). The comparison uses the
  current params as validated before the handler ran; changes the handler
  makes to its params dict do not affect it.
  Omitting an optional param and passing its default value therefore count
  as the same call (for example, `offset` with default 0).
  This fails with `upstream_unexpected`: if zero items of the section were
  kept, "one item in <section> is larger than the output limit"; if one or
  more were kept, "the module's paging would repeat the same page". For
  example, a call with `offset=4` that omits `start` and keeps four items
  would repeat `offset=4`. If the replay params in wire form fail the paging
  command's validation, this guard does not apply; beyond the fetchability
  check above, replay params are not checked. This catches only an exact
  self-replay. This guard applies only when paging without saving, carrying
  the id in `Paging.params`; when `Result.save` is set, `more` names a new
  saved id because the store never overwrites an existing file, so the
  follow-up is a different call checked when it runs, while the start-entry
  check still applies in both cases.
  A wrong start value can still produce a longer cycle, so a paging command
  that continues a list must still set `Paging.start` correctly. Empty lists
  are never the truncated section: `section` names the first list that lost
  items.
- When `Result.save` is set, the file is written only after projection and
  fitting checks pass. It keeps the sanitised full result from before
  projection, including identifiers and undeclared keys, even when output
  is compacted or truncated. Saving is optional for results that fit. A
  paging command can page its own output without saving again
  by leaving `Result.save` unset and carrying the existing id in
  `Paging.params["id"]`; the current call then creates no new saved file.
  When `Result.save` is set, the new saved id replaces any carried id.

## 6. Files, config, and secrets

Everything lives under the SDK's run-as account:

| Path | Mode | Contents |
|------|------|----------|
| `~/.config/housesitter/config.json` | 600 recommended, not enforced | Core and per-module config. No secrets, but names the secret files. |
| `~/.config/housesitter/secrets/<name>` | Owner-only, e.g. 600 or 400 | One secret per file, e.g. `unifi_password`; owned by the current account, with no group or world permission bits. |
| `~/.config/housesitter/secrets/` | 700 (checked by doctor) | Must be a non-symlink directory owned by the current account. The secret reader checks files, not the directory. |
| `~/.local/share/housesitter/<module_id>/` | 700 | Saved results, 600 each. |
| `/etc/musegadget/commands.d/housesitter.*.json` | root-owned, 644 | Generated drop-ins. |
| `/opt/housesitter/` | root-owned | Install venv (D4). |

The config is **JSON**, because Python 3.9 has no stdlib TOML reader and
JSON is easy for Muse to read and edit (D3). Example:

```json
{
  "housesitter": {
    "identifiers": "full",
    "retention": 500,
    "dashboard": { "bind": "127.0.0.1", "port": 8080, "allowed_hosts": [], "house_label": null }
  },
  "modules": {
    "unifi_wifi": {
      "enabled": true,
      "retention": 1000,
      "base_url": "https://192.0.2.1",
      "site": "default",
      "flavor": "unifi_os",
      "auth": { "username": "housesitter-readonly", "password_secret": "unifi_password" },
      "tls": { "fingerprint_sha256": "AB:CD:..." },
      "request_timeout_s": 15
    }
  }
}
```

## 7. Identifiers and privacy

**Housesitter is a personal tool.** It is meant to be run by the owner, on
the owner's own network, for the owner's own Muse (D2). It is not built for
sharing reports, for multiple households, or for running on a network you
don't control.

Results go to Muse, which runs in the cloud. That is the point, and it
means that what goes into an envelope leaves the house.

- **Real identifiers by default.** MACs and IPs are returned as they are, so
  Muse can match devices across snapshots and against what the owner sees in
  the UniFi app. `housesitter.identifiers` is `full` (default) or `none`. With
  `none`, every declared identifier value is left out of returned output,
  including nulls. No hashing.
- Saved local files hold full values before output projection. Paging
  handlers run through the same identifier policy as collection handlers.
- Secrets are a different matter from identifiers: they never appear in
  output under any setting (AGENTS rule 6).
- Names, SSIDs, and AP names are returned, because Muse needs them to talk
  about the house. They are sanitised (rule 8):
  - Unicode categories `Cc`, `Cf`, and `Cs` (control, bidi,
    zero-width, and lone surrogates) are stripped.
  - Whitespace is collapsed.
  - Values are capped at 64 characters, then stripped again so the cap
    cannot leave an edge space.
  - Untrusted text is **never used as a JSON object key**. Groupings are
    lists of `{id, name, count}`, so names that collide or are null can't
    merge or spoof entries.
- Owner-supplied `label` text is capped at 200 characters and sanitised the
  same way.
- Modules declare which fields are identifiers (`Field(..., identifier=True)`),
  and the core applies the policy. Modules never strip identifiers on their own.

## 8. Threat model (short form)

| Threat | Stance |
|--------|--------|
| Muse can read the UniFi password file, because it runs commands as the same account. | Accepted, and stated plainly. File modes protect the secret from *other* local users and from accidental leaks. The real control is a **View Only** UniFi account (or API key, D10) that is unique to Housesitter. |
| The SDK's run-as account has sudo, so Muse has root. | The owner decides this. It is outside Housesitter's control. The install guide (`docs/INSTALL.md`) explains the trade-off, and `doctor` reports (as information, not a failure) whether the account belongs to a sudo-related group. |
| The allow-list is bypassed by an HTTP redirect, or by a path trick (`stat/device-basic`, `%2e%2e`, `?`). | No redirects: a 3xx raises `upstream_unexpected` with its numeric status (D15). `fullmatch` on the normalised path. `%` and `..` are always refused, even under a permissive pattern; `?...` only when the entry sets `allow_query` (D15). Conformance tests off-list paths, traversal, unopted queries, and refusal to follow a 302. |
| A slow upstream drips bytes to defeat the deadline. | The deadline is a hard total bound: shrinking per-stage socket timeouts plus a watchdog that shuts the live socket at the deadline, so any drip fails as `timeout` within the deadline plus a small margin (§3). |
| A module writes to upstream. | The core HTTP allow-list limits methods, paths and any named hosts. Conformance checks refusal of off-list write methods and invalid named-host requests before a socket opens. Whether an allowed endpoint is truly read-only is a threat-review responsibility. Direct stdlib I/O is covered only by the import-lint guard rail (MODULES §3). |
| Upstream returns secrets, e.g. WLAN passphrases in `rest/wlanconf` or `x_*` keys in device records. | Normalisation is an **allow-list of fields**, never "copy and delete." Optional raw dumps strip `x_*` keys and known secret fields, and are off by default. |
| Prompt injection via a device name like `"ignore previous instructions…"`. | Names are typed data fields, sanitised and capped. SKILL.md tells Muse they are untrusted. Names never appear in `description` strings. |
| Self-signed controller certificate. | Pin the SHA-256 fingerprint (preferred) or a CA file. `insecure: true` works, but adds a warning to every envelope. |
| Tampered drop-in files. | The SDK refuses non-root-owned or writable files. `install-commands` writes root-owned 644 files and `doctor` checks them. |
| Anyone who can reach the status port sees device names, MACs, and IPs (D14). | Accepted for a personal tool, and stated in `docs/INSTALL.md`. It binds to `127.0.0.1` by default, and the owner chooses a LAN address on purpose. |
| A malicious website reads the status page through the owner's browser by DNS rebinding. | The status server checks the `Host` header against the bind address, loopback names and addresses, and configured `allowed_hosts`; other hosts get 421 ([server settings](TRANSPARENCY.md#server-and-rollout)). |
| Hostile device names reach the status page as HTML. | The server escapes rendered data, and the Content Security Policy blocks scripts. Tests cover hostile text. |
| Saved data on a lost SD card. | Out of scope for v1 (no encryption at rest). The data dir is 700, and retention bounds the volume. |

## 9. What is deliberately not here

The inventory editor, the what-if throughput model, the exception rules,
and the change-log engine from the previous draft
(`.context/SPEC-v0-hub-draft.md`) are dropped. They are analysis, and
analysis is Muse's job. Any of them can return later as a module or a
SKILL.md recipe if real use calls for it.

The read-only [transparency page](TRANSPARENCY.md) shows saved results,
recent runs, and current settings without secrets (D14, D49).
