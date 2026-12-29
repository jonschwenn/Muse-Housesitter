# Security watch: core changes

Jon approved these changes on 2026-12-29. Core implements all four in step 3
of the [security watch design](security-watch.md#order-of-work).
The [`security_watch` module](../modules/security_watch.md) uses them and
is **Planned**.

## 1. Keep the newest save of each kind

When pruning, `FileStore._prune` keeps the newest file of each kind.
Previously, a snapshot every five minutes could push out a daily
`versions` save in under two days.

Core selects files for deletion oldest first, down to `retention`. It
orders them by filename timestamp, then id. It then removes the newest
file of each kind and the file just written from the deletion list (D40).
It selects no replacements. A directory can therefore hold up to
`retention` plus the number of kinds. Each module has at most three kinds
today. A value of `retention: 0` keeps everything. The rule applies
automatically without a setting or per-command flag.

**Tests.** One `versions` save followed by more than `retention` snapshots.
Retention 1 with three kinds. Two saves of one kind in the same second.
A clock that steps back. Kinds where one name starts with the other,
such as `snap` and `snap_full`.

## 2. Read installed versions through `ctx.installed()`

Core reads local saves and hands the calling module a checked copy.
Modules still never import or call each other.

Set the module's `reads_installed` class attribute to `True` to opt in.
The default is `False`. A call to `ctx.installed()` without the opt-in
raises `NotAllowed`. The attribute appears in `housesitter.describe`.

`ctx.installed()` returns a tuple with one `InstalledVersions` record for
each other enabled module with a command named `versions`. The tuple is
ordered by module id.

| `InstalledVersions` field | Type | Meaning |
| --- | --- | --- |
| `module_id` | string | Module that made the save. |
| `collected_at` | datetime? | When the versions were read, in UTC. Null without a usable save. |
| `versions` | tuple | `InstalledVersion(title, model, version, count)` rows. `model` and `version` can be null. |
| `problem` | string? | `missing` if there is no save, `unreadable` if the newest one cannot be read, otherwise null. |

Core reads only the newest `versions` save. If it is damaged, core
reports the problem without falling back to an older save. Core copies
only the four row fields, cleans untrusted text and caps it at 64
characters. The `count` must be an integer of at least 1. A missing
`model` key reads as null. A missing `title`, `version` or `count` key,
or a missing or invalid `collected_at`, makes the save unreadable.
One bad row or more than 500 rows also makes the save unreadable.
Core never runs a command or contacts a system for this read.

**Tests.** A disabled module, no save, and a damaged newest save with
a good older one. Extra keys and identifiers that must stay out of the
result. Hostile titles, wrong types, missing keys, 501 rows, and a module
without the opt-in.

## 3. Keep a durable state file through `ctx.state`

Each module can keep one JSON object in
`~/.local/share/housesitter/<module>/state.json`, written with mode 600.
The filename is outside saved-result retention.

```python
doc = ctx.state.load()          # dict, or None if there is no file yet
with ctx.state.edit() as doc:   # locked; {} if there is no file yet
    doc["key"] = "value"        # written when the block ends without an error
```

`edit()` takes an exclusive lock on a separate lock file before it loads
the current document. On a clean exit it flushes the new document to
disk and replaces the file atomically. An exception inside the block
leaves the old file in place. It waits at most 5 seconds for the lock,
or until the command deadline if sooner, then fails with `timeout`.

Make HTTP requests before the edit block. A slow feed inside it would
block `ack`. Core refuses both `ctx.http()` and requests on sessions
opened earlier inside an edit block.

A file can hold at most 4 MiB. Core refuses a larger document and keeps
the old file. It refuses non-string keys at any depth and lone
surrogates in keys or values.

A usable state file must be a regular file owned by the current user,
with no group or world permissions. Symlinks are refused. For damage,
`load()` and `edit()` fail with `config_invalid` and a fixed sentence.
The owner can move the damaged file aside to start again. Doctor and
the status page can load state. Their `edit()` fails.

**Tests.** Concurrent edits from two processes lose no update. A process
killed before replacement leaves the old file whole. Other cases cover
an exception inside the block, a held lock, an empty file, invalid JSON,
a list, an oversized document, a symlink, wide permissions, and a request
inside `edit()`.

## 4. Name the host in the allow-list

`Allow(method, pattern, allow_query=False, host=None)` limits methods
and paths. A rule can also name an exact lowercase DNS host. Wildcards,
trailing dots, IP addresses and ports are refused. A final label made
of digits or hexadecimal with a `0x` prefix is also refused. If any
of a module's entries names a host, the registry requires all of them to.

For a rule with a host, a request must use HTTPS on port 443 to that
name. The check runs when the session makes a request. If no entry
matches, core raises `NotAllowed` before name lookup or socket creation.
Sessions for modules with named hosts use system certificate checks.
Session construction refuses active TLS overrides such as `insecure`,
a pinned fingerprint, a CA file or a hostname override.

The status page and `housesitter.describe` show the host beside the
path. For modules whose rules name no host, the session chooses its
host as before. The client never follows redirects.

**Tests.** Wrong hosts, schemes and ports. A trailing dot, uppercase
rule names, and a look-alike host such as `www.cisa.gov.example`.
A path allowed on one host and requested on another. A mixed
allow-list and each refused TLS option. Conformance checks requested
bindings against the named hosts, checks recorded methods and paths,
and probes refusals with the real host rules.

## Decisions to record

[D60](../DECISIONS.md#d60-core-support-for-security-watch-2026-12-29-jon)
records these decisions.

1. Comparing installed and fixed versions is allowed under hard rule 2.
   It states a fact. Urgency and advice stay with Muse. Jon agreed on
   2026-12-28. The comparison code comes with the module.
2. Retention keeps the newest save of each kind. This amends D6 and D40.
3. A module can opt in to read other modules' installed versions through
   core. Hard rule 9 keeps its wording.
4. A module can keep one state file.
5. Allow-list entries can name a host.

## Rejected

- **A separate retention setting for `versions`.** No case needs the
  extra setting.
- **Passing versions as command parameters.** Muse would have to run two
  commands and copy their output every 30 minutes, which costs tokens.
- **Letting modules read each other's saves directly.** It would expose
  identifiers and tie modules to each other's file formats.
- **A small database.** One JSON file is easier to read and repair.

## Who and how

`muse-spark-1.3` at max implemented the four changes. Core work is
off limits to Ember until stage 3 (D47). The plan calls for one PR
with one commit per change. Core work is high risk under REVIEW.md,
so Claude handles gates 2 and 3.
