# Review gates

A change is **done** only after it passes every required gate below, in order.
Record the result of each gate in the PR description, with one line per
finding: `fixed`, `won't fix: <reason>`, or `not a problem: <reason>`.
Gates 2–4 are adversarial. The reviewer's job is to find what is wrong, not
to confirm that the author is right.

| # | Gate | Who | Required for |
|---|------|-----|--------------|
| 1 | Automated checks | CI | every change |
| 2 | Independent agent review | a fresh agent from a model family other than the author's | every change to code |
| 3 | Threat and privacy review | a fresh agent from a model family other than the author's, or Jon | new module; any change to http allow-lists, secrets, identifiers, envelope, storage, drop-ins, or install |
| 4 | Spec-vs-code review | a fresh agent from a model family other than the author's | every change that touches code or docs |
| — | Deep red-team review | a fresh agent from another model family | optional; considered for the changes listed in its section |
| 5 | Human sign-off | Jon | every merge to `main` |

## Evidence: before and after (every PR)

Every PR shows what changed in Housesitter's output, **before** and
**after**, inside the PR itself (D13). There are two forms, depending on
what changed:

| Component | Evidence |
|-----------|----------|
| Command-line output (envelopes, `describe`, `doctor`, errors) | **Text diffs.** CI posts one PR comment. Each changed scenario shown has a diff. Diffs break long JSON text at `\n` escapes. Full before and after outputs appear in collapsible sections when they fit. These copies go first when the comment is too long (D46). |
| Web UI (any page Housesitter serves, if one ever exists) | **Rendered screenshots.** A headless browser captures each page before and after, plus a highlighted visual diff, with before captures skipped only when no capture-affecting path differs (D38, below). The images are hosted on the `pr-evidence` branch (D12) and embedded in the same comment. |

Every PR gets the Web UI section below when the artifact has
`ui_manifest.json`, even when neither side has `web/`. The comment is
text-only when the artifact has no manifest, and the `pr-evidence` branch
is created on first use.

**Status:** text diffs are built (`scripts/pr_evidence.py`, tested in
`tests/test_pr_evidence.py`), and so are rendered screenshots
(`scripts/ui_evidence.py`, tested in `tests/test_ui_evidence.py`).
PR #1 predates the tooling and has no evidence.

**How it works**
- `tests/evidence/scenarios.json` lists the fixture-house scenarios:
  `describe`, `doctor`, other CLI checks, and these `unifi_wifi` cases:
  typical and empty snapshots; no config (`config_invalid`); rejected login
  (`upstream_auth`); wrong certificate fingerprint (`upstream_tls`); a large,
  truncated snapshot and its first follow-up page; and a snapshot followed
  by `get` of its saved id, using the empty fixture set for that round trip.
- `scripts/pr_evidence.py` runs every scenario on the PR's base (`main`, in
  a temporary worktree) and on its head. A scenario with a `"fake"` key
  starts the head tree's `scripts/fake_unifi.py` on `127.0.0.1` with an
  OS-assigned port, serving the head tree's invented fixtures from
  `tests/fixtures/unifi_wifi/`. Both trees run the real CLI against that
  same fake and fixtures; the base tree's fake and fixtures are never used.
  This gives both sides identical input, including fixtures added by the PR.
  The fake options are `fixture_set` (`typical`, `empty`, or `large`),
  `reject_login` (every login gets 401), `bad_fingerprint` (pin a wrong
  certificate fingerprint in config), and `admin_role` (the account's
  `self` record is an admin, for the doctor role line). The `doctor --check`
  scenarios blank `data.modules[].tls[]` `port` and `fingerprint_sha256`,
  which change with each run's port and throwaway certificate.
- Each run gets a fresh `HOME` and a minimal environment: the variables the
  SDK gives drop-in commands, plus `PYTHONPATH` and `PYTHONDONTWRITEBYTECODE`.
  Fake scenarios write `config.json` and the `unifi_password` secrets file
  there, the same two files a user sets up. The password is invented and
  contains `PLANTED-SECRET`; a test checks that it never appears in output
  or `results.json`. A real config or secret can't be *found* through
  `HOME` or the environment. That guards against accidents, not against
  code that reads absolute paths on purpose.
- A fake scenario's `"steps"` runs several CLI calls in the same HOME.
  `$saved_id(N)`, `$more_command(N)` and `$more_params(N)` replay values
  from an earlier step's envelope, counting from zero. Each step has its
  own output header; the table's command column joins every step with `&&`.
- A fake scenario can set `"render": "data-counts"` (the default is
  `"full"`; unknown values fail with an error). In each step's JSON envelope,
  lists anywhere inside `data` become `"<N items>"`. Scalars and objects
  stay, so summary counts remain visible. Everything outside `data`,
  including `truncated`, `more` (command, params, remaining), `warnings`
  and `source`, renders in full, subject to volatile-key blanking below.
  Each step header says "(data lists shown as item counts)". Only the large
  scenario uses this mode; paging still diffs, and its changed section is
  about 4 KB. The size column still measures raw output. Counts hide a
  change to individual records when the number of records stays the same,
  so "unchanged" for this scenario means the projection is unchanged;
  per-record output is compared in the typical, empty and `get` scenarios.
  A fake scenario's rendered text must fit the publisher's budget; use
  `data-counts` or a smaller fixture set when needed.
- One throwaway self-signed certificate is made with `openssl` per evidence
  run and never committed. If `openssl` is missing or the fake cannot start,
  the scenario stays visible as `(skipped on base/head: reason)`, with the
  actual side named. With `HOUSESITTER_REQUIRE_TEST_TOOLS=1`, as set in CI,
  missing `openssl` fails the run instead.
- The script writes structured results to `results.json` and a local
  preview to `evidence.md`: a summary table (scenario, changed or unchanged,
  and raw output size as the SDK measures it), then a diff for each changed
  scenario. For steps, the size column is the largest single call's raw
  size, not the combined rendering. The results schema requires every field
  the renderer reads, with valid UTF-8 strings.
- Volatile values become `<volatile>`: `collected_at` and `saved` at any
  depth, and `more.params.id` only from the envelope root. Data fields named
  `id`, including AP and client MACs, stay intact. The run's own saved ids
  and `collected_at` values are also blanked by exact-string matching only
  in each step header's echoed `$ housesitter ...` command line. This
  matching never touches output bodies or stderr: bodies are blanked only
  through volatile keys, and stderr stays verbatim. The port and certificate
  fingerprint do not reach output.
- A scenario that is meant to fail (an error case) sets `"expect_exit"`. The
  comment calls out any scenario whose exit code doesn't match, and
  `tests/test_pr_evidence.py` fails on it.
- In `.github/workflows/ci.yml`, the `evidence` job runs the capture and
  comment scripts on every PR with a read-only token: all jobs in that
  workflow have `contents: read` and nothing else. It checks out shallowly
  (`fetch-depth: 1`), then fetches exactly the event's base and head commits
  by SHA at depth 1 and adds the base worktree. It needs no full history
  and never substitutes a moving branch tip. It writes the text
  comment body to the job summary and uploads the evidence artifact
  (`results.json`, `evidence.md`, plus the UI PNGs and `ui_manifest.json`,
  if any). Before uploading, it runs `scripts/evidence_checks.py check` on
  that file set, using the publisher's refusal checks. A claimed base skip
  is re-verified against local git objects before upload. A refusal fails
  `evidence` and turns `ci-ok` red. This catches honest mistakes only: a
  PR controls its own copy of the checks. The job never pushes or comments.
  The `ci-ok` job passes only when `test` and `evidence` both passed or
  were skipped on purpose.
- A separate privileged workflow, `.github/workflows/evidence-publish.yml`,
  runs on `workflow_run` after each CI run and always executes the file from
  the default branch — never PR code. It resolves the PR number through the
  API from trusted event data (head branch and head repository owner;
  `workflow_run.pull_requests` is empty for forks), verifies the API's
  current head SHA still matches the run's head SHA, validates the artifact
  as fully untrusted data via main's `scripts/publish_evidence.py render`,
  rebuilds the text section from validated `results.json` and the Web UI
  section from the validated manifest with main's renderers, pushes only the
  validated PNGs to the orphan `pr-evidence` branch (below), and creates or
  edits **one** bot comment. Fork PRs get the comment too, because the
  write token belongs to this workflow, not to the PR. When the artifact is
  invalid, it pushes no images and posts a fixed refusal notice containing
  only main's text and a reason code: `missing`, `too_large`, `bad_png`,
  `bad_schema`, `bad_skip`, `stale_head`, `render_error`, or `publish_failed`.
  These mean missing or unreadable input, a size-limit breach, an invalid
  screenshot, invalid evidence data, an unverified base skip, a mismatched
  artifact head, a render failure, or a publishing failure, respectively.
  `bad_skip` covers a changed path outside the safe list, a mode change,
  a changed symlink or submodule entry, mismatched compared SHAs (including
  a moved base), a skip claimed by a fork PR, or a failed or truncated
  tree fetch.
  `publish_failed` covers a
  failed image push or any failure to read or validate the rendered comment
  or refusal file, including an unknown refusal reason. These failures fall
  back to the fixed notice under the same publishing checks. A stale or
  ambiguous PR lookup still publishes nothing. The head is re-checked
  immediately before every push attempt. The comment job is serialised per
  PR with the job-level group `evidence-comment-<PR>` and
  `cancel-in-progress: false`; there is no workflow-level group. Inside that
  job, the head is checked before the comment lookup and again immediately
  before writing; a moved head stops without writing. Every evidence or
  notice body starts with a hidden marker carrying the head SHA, run id,
  attempt and outcome from trusted event data. Main's `decide-write` reads
  only the bot's own marker comments: a comment from a newer CI run is kept
  (ordered by run id, then attempt), whatever head it names. A genuinely
  newer push gets a newer CI run id, so it can still publish. A notice never
  replaces same-head evidence. Even when it skips writing, the job removes
  duplicate bot marker comments, keeping the winner: the newest run, with
  same-head evidence preferred over notices. GitHub keeps only one pending
  job per group: a later arrival can replace it. If that later run is stale,
  it writes nothing; the previous comment stays and names its head SHA.
  Re-run the publisher to recover the missing update (D34).
- Each CI `test` job runs pytest with `--junitxml`, writes a results table
  to its job summary page, and uploads `test-results-<matrix python>`.
  The publisher downloads the XML and reads the run attempt's test-job
  conclusions from the GitHub API. Main's `scripts/publish_evidence.py
  render` adds a one-line `**Tests:**` summary under the evidence heading,
  including failing names when space permits.
  - Verdicts come from the API. For duplicate jobs reporting the same
    Python version, the worst conclusion wins regardless of job order.
    Only `failure` and `timed_out` show as failed; other non-success
    conclusions show as `job <conclusion>` (for example, `job cancelled`).
  - Counts and names from PR-produced XML are **author-attested**, like
    the text diffs. Main's `scripts/test_results.py` accepts only UTF-8,
    strips a UTF-8 byte-order mark, and rejects other encodings before
    parsing. It caps XML size and element count, rejects `DOCTYPE` and
    `ENTITY`, validates counts and suite versions, and allows only
    length-capped names with a fixed set of characters. If failures +
    errors + skipped exceed tests, the file is invalid for the comment
    line; the CI job summary table still renders those counts as a
    convenience view. At most 20 failing names appear; others are counted
    but not shown. Failure messages and tracebacks are never published.
  - Jon's option A (D21): missing or invalid results or unusable job data
    degrade only the Tests line: `results unavailable`, `no test jobs
    found`, or `no valid results file`. Test data never blocks the publish
    or hides the screenshots and diffs reviewers need. Invalid UI artifacts
    still refuse the evidence and produce the fixed notice.
- CI and the publisher use the same fitting code and one 60,000-byte budget
  for the whole comment as posted. The measurement allows for the longest
  hidden marker and counts image links with their final 40-character commit
  SHA, including the growth from replacing each placeholder. If the comment
  is too long, the publisher drops full before and after copies one section
  at a time, starting with the largest section. Each affected section keeps
  its diff and adds a note pointing to `scripts/pr_evidence.py --results-out`. The Tests
  line and screenshots stay in full during this step. If more space is
  needed, the publisher drops failing test names (counts and verdicts
  stay), then uses a fixed short Tests line, then drops that line. Next it
  reduces screenshot details to a table with a notice, then to a pointer.
  As a last step, it keeps only as many whole scenario sections from the
  start as fit.
  Omission notices count toward the same budget; they name at most five
  omitted scenarios, followed by "and N more" for the rest. If the remaining
  body still cannot fit, the evidence is refused. The workflow's final
  check also enforces 60,000 bytes on the stamped body with final image
  links before posting.
- Trust model (the fine print that makes the above honest). The `CI`
  workflow runs on `pull_request`, so its file comes from the PR: a PR that
  edits `ci.yml` controls that run's jobs, including what the artifact
  contains — which is why the publisher treats the artifact as hostile and
  why `ci.yml` itself is a protected path under `ci-guard` (D16). The
  publisher's guarantees (runs main's code, resolves the PR from the API,
  validates before pushing, pins URLs) hold because `workflow_run`
  workflows always run from the default branch, and the resolve step also
  pins the workflow file path, so a same-named workflow a PR adds cannot
  trigger a publish. A malicious PR can therefore break or fake its own
  evidence, but it cannot get a green `ci-ok`/`ci-guard` pair onto `main`
  through the guard, and it cannot publish a fake comment. The text diffs,
  the UI check results, the table, and the pixels are all
  **author-attested**: PR code produces them, exactly like the text diffs. A
  red CI run is reliable for honest mistakes, not against a malicious PR.
  Screenshots remain a review convenience, never trusted fact (D16).
- The `main` ruleset also requires `ci-guard`
  (`.github/workflows/ci-guard.yml`, D16): on `pull_request_target` from
  the base commit, it lists the PR's changed files through the API and fails
  when the PR touches a protected path unless its head branch is in this
  repository and its author has admin, maintain, or write permission.
  Fork PRs touching protected paths always fail; a maintainer must recreate
  the change on a branch here (D32).

  **Trusted hygiene scan (D31).** The same job runs the base commit's
  `scripts/hygiene_scan.py` with `python -I`, which ignores environment
  settings for the interpreter. It fetches `refs/pull/<N>/head` as git
  objects, verifies the SHA against the event's head SHA, and reads the
  whole head tree through `git ls-tree` and `git cat-file --batch`. It
  never checks out, imports, or runs PR code. SHAs arrive through
  environment variables. PR content stays data throughout.

  - Any symlink or submodule entry anywhere in the head tree fails the
    check. Symlinks and submodules are not allowed in this repo.
  - Limits are 10,000 tree entries, 2,000,000 bytes per file (2 MB), and
    32,000,000 bytes in total (32 MB). The entry cap applies while reading
    the tree. A 300-second deadline applies through the last file, and the
    scan step has a six-minute timeout. Exceeding a limit or encountering
    an unreadable or malformed tree fails the check.
  - Each check records at most 1,000 problems per file, followed by an
    exact count of further problems; the check still fails. Problem
    messages give the rule, path, and file line, never the flagged value
    (only its length for SSIDs). Line numbers refer to the original file,
    including lines omitted by suppressions. JSON web token and
    session-cookie matching take linear time with unchanged detection
    rules.
  - The workflow lists at most 200 problem records and 1,000 suppression
    locations, with counts of any remainder. Every `hygiene: ok` line is
    counted; listed suppressions show only `path:line`, never their content.
    A printed path, including one in an error, appears as itself only if
    it uses plain ASCII letters, digits, `.`, `_`, `/` and `-`, is at most
    200 characters, and no secret pattern matches it or any path component.
    Every other path appears as `[path N]`. The number repeats for that
    path within one scan, resets each scan, and is not derived from the
    name. Output is capped at 100,000 UTF-8 bytes, including the truncation
    marker. Capped problem and suppression lists keep exact totals.

  **Protected-suite import check.** A test in `tests/test_ci_guard.py`
  checks that local imports from `tests/` and file loads from `scripts/`
  used by protected suites are also protected (the full path list is in
  D16). It follows imports transitively, including static imports at any
  depth, relative imports, `from package import submodule`, parent package
  `__init__.py` files, and `tests.*` imports from the repository root.
  It also covers literal-string `import_module` and `__import__` calls,
  including literal `package` and `fromlist` arguments, and literal
  `spec_from_file_location` paths. Imports built at run time are out of
  scope. This is a drift check for honest mistakes. The trusted hygiene
  scan is the tamper-proof part; the protected-suite re-run in `ci.yml`
  still executes PR code and pytest config. Conformance, the import lint,
  and the stdio-guard tests must run PR code; human review, including
  gate 3, covers changes through ordinary source files that cannot all be
  protected.
- Web UI screenshots work the same way, with the browser in the loop. In
  the `evidence` job, `scripts/ui_evidence.py` serves each tree's own
  `scripts/dev_dashboard.py` with that tree's own `web/` and fixtures, and
  captures every fixture in `tests/fixtures/dashboard/` at phone (360x780,
  full page), desktop (1280x900, full page, light and dark), and e-ink
  (800x480, never full page). A tree without `web/` contributes "no page"
  for its side. CI captures with Google Chrome on GitHub's runner
  (`--browser-channel chrome`); local runs use Playwright's bundled
  Chromium. The top-level `browser` in `ui_manifest.json` records the
  `--browser-channel` value (or `chromium` when unset) and the launched
  browser's version, using the head's record, else the base's, else `null`
  when neither side has `web/`; the manifest stays at version 1,
  and older readers ignore the extra key. The comment names that browser
  and version only when it lists captures. Playwright is a dev/CI-only
  extra (`ui` in `pyproject.toml`), never a runtime dependency.
- Base dashboard captures are skipped only when no capture-affecting path
  differs between the PR's base and head trees (D38). Every differing path
  must be on the fixed safe list defined by `UI_SKIP_SAFE_DIRS` and
  `skip_safe_path` in `scripts/evidence_checks.py`:

  - `docs/`, top-level `*.md` and `LICENSE*`: prose that is neither served
    nor read by installation or capture.
  - `install/`: Pi setup scripts that the evidence job never runs.
  - `tests/`, except `tests/fixtures/dashboard/`: tests do not supply pixels;
    dashboard fixtures do, so their changes force full captures.
  - `src/housesitter/`: captures use the fixture server and never import
    this package. Other `src/` paths are unsafe: an editable install puts
    `src/` on Python's import path, where a new file can affect startup.
  - `.github/`, except `.github/workflows/ci.yml`: other workflows and
    templates do not drive capture; `ci.yml` sets its browser and views.

  Everything else forces full captures, including `scripts/`, `web/`,
  `pyproject.toml` and new top-level paths. A mode change or a changed
  symlink or submodule entry also forces full captures, even on a safe
  path. The PR decides with `git diff-tree`; a test runs the actual
  `ci.yml` decision step against a temporary git repository.

  Head captures and every UI check still run. The manifest records
  `base_skipped: "ui_inputs_identical"` and the compared `base_sha` and
  `head_sha`. Every comment size tier, including the smallest pointer-only
  tier, states "Before not captured: UI inputs identical."
  Fork PRs never skip: the decide step captures both sides, and main's
  publisher refuses a skip claim unless the PR's head repository is this
  repository. Nothing trusted records which base a CI run compared, so the
  base check below binds a claim only to the current base; limiting skips
  to same-repository heads keeps that gap away from outsiders (D16).
  Main's publisher checks the manifest's size and file type before reading
  it. It requires the recorded SHAs to match the PR's current head and the
  base it resolves from the API. If main has moved, publication refuses
  with `bad_skip`; update the branch so the next run evidences the new base.
  The publisher independently applies main's safe list to GitHub API tree
  listings, comparing path, mode, type and object id. It fetches the head
  tree from the head repository, including for fork PRs. An unsafe change,
  SHA mismatch, failed tree fetch or truncated listing refuses with
  `bad_skip`. Token permissions are unchanged.
- Capture file names are `<fixture>__<view>__<side>.png`, parsed from the
  right (the view and side are fixed words). Fixture stems are lowercase
  alphanumerics plus `-` and single `_`, at most 48 chars, with no `__`
  inside; anything else fails validation. The page-height check measures
  the whole page: above 120,000 CSS px (`MAX_PAGE_HEIGHT_PX`), it records a
  "page taller than 120000 px" check failure. This limit covers the
  600-client stress fixture (~104,200 px on phone) with headroom and bounds
  runaway pages. Saved full-page screenshots are separately cropped to the
  top 8,000 CSS px (`MAX_SHOT_HEIGHT_PX`); this crop is not a check failure.
  It keeps each image well under the 8 MB per-image cap and readable in a PR
  comment. In Google Chrome on the CI runner, the stress fixture's
  full-height shots were ~9 MB each, so main's publisher refused the whole
  evidence upload. A visual change only below the first 8,000 px of a page
  will not appear in the screenshots or the pixel diff. If the PNG total
  exceeds the 40 MB push cap, full-page captures are shortened further,
  largest capture first, through 8,000, 6,000, 4,000 and 3,000 px. Base,
  head and diff images are shortened together where needed; e-ink is never
  cropped. The manifest records `crop_px`, and the comment warns at that
  height that "changes below this line are not shown." Under the cap,
  this extra cropping leaves images unchanged. If the minimum still does
  not fit, the evidence job fails.
- The same script runs the UI checks, and any failure fails the `evidence`
  job: a console error or warning, a page error, a CSP or Trusted Types
  violation, a dialog, horizontal page overflow, internal clipping (an
  element with `overflow` hidden/clip whose scroll size exceeds its client
  size by more than 1 px; intentionally scrollable regions are allowed), an
  e-ink shot that is not exactly 800x480, and a page taller than the
  120,000 CSS px page-height limit. A failed `evidence` run still gets its
  comment: the publisher accepts
  `success` and `failure` conclusions, the Checks column shows the failures,
  and a top-line notice says the checks failed. `ci-ok` still fails, because
  `evidence` did.
- When the base is captured, capture pairs are classified as added, removed,
  changed, or unchanged by decoded pixel equality, not file bytes: a stdlib `zlib` PNG decoder keeps
  the comparison a unit-testable pure function with no new dependency
  (byte-identical files short-circuit, which is sound, and anything else is
  decoded and compared pixel by pixel). In the comment, added captures get
  only the after image and a note that the base has no page; removed captures
  get only the before image and a note that the head no longer has the page.
  Unchanged captures get a table row only, with no images. Changed pairs get
  before and after images plus a highlighted diff image: agreed pixels
  dimmed towards white, differing pixels red. A
  pair whose PNGs won't decode is marked changed with no diff image and a
  "diff unavailable" note, instead of crashing before the manifest is
  written.
- The publisher (main's `scripts/publish_evidence.py render`, calling into
  main's `scripts/pr_evidence.py`) builds the Web UI section from the
  validated `ui_manifest.json` — it never pastes pre-rendered markdown
  files from the artifact, and the `evidence` job's `evidence.md` carries
  the text section only. The comment carries only known boilerplate plus a
  table and images built from the re-validated manifest. The `<details>`
  summary is fixed text, "Screenshots"; fixture labels appear only in code
  spans. The renderer checks capture names against the capture regex,
  status against the
  added/removed/changed/unchanged enum, view against the known views,
  problems escaped (code spans) and length-capped, browser channel against
  an allow-list (`chromium` → Playwright's bundled Chromium, `chrome` →
  Google Chrome, `chrome-beta` → Google Chrome Beta, `msedge` → Microsoft
  Edge), and browser version against 1–4 dot-separated groups of digits,
  at most 32 characters. The manifest must be an object with a `captures`
  list, or the evidence is refused with a fixed notice. Each capture's
  image fields must fit its status (added: only an after image; removed:
  only a before image; unchanged: none), only a changed capture without a
  diff image may carry a diff error, and removed must carry no check
  problems. Entries that break these rules are dropped and counted in the
  "Omitted N UI capture(s)" note, so a hostile manifest cannot push images
  the comment never shows or report check failures for a page that no
  longer exists. An unrecognised browser gets "The manifest does
  not record a recognised browser." followed by the images sentence; bad
  values are never echoed. In the published comment, the browser and images
  sentences appear only when at least one capture passes validation. With
  no captures to list, the published comment has no table, not even an empty
  header. In the published comment, the nothing-to-show sentence appears
  only when the manifest's `captures` list is empty. The note
  "**Omitted N UI capture(s) with invalid manifest entries.**" appears only
  when at least one entry fails validation. The two never appear together.
  Image URLs always match
  `https://raw.githubusercontent.com/<repo>/__HOUSESITTER_EVIDENCE_SHA__/pr/<n>/<head-sha>/<capture-name>`
  exactly. The text section is also rebuilt by main; `evidence.md` is
  never read by the publisher. Command output stays inside fenced code
  blocks, and the header says it comes from the PR's own CI run.
  Scenario titles and ids in the text section go through code spans
  the same way. This protects against accidents and hostile *data*; a
  hostile PR author controls the PR-side building scripts, but those scripts
  never run in the publisher (see the trust model above).
- Image URLs carry a placeholder for the evidence push commit SHA. The
  publisher substitutes the real SHA only after pushing (main's
  `publish_evidence.py substitute`, which validates the SHA), so every image
  URL is pinned to an immutable commit and never changes afterwards. When
  the run brings no PNGs (every capture unchanged, or no web UI on either
  side), it skips the commit and push entirely and still posts the comment,
  which then needs no SHA. The repo is public, so
  `https://raw.githubusercontent.com/<owner>/<repo>/<sha>/<path>` works.
- Trust model, publisher side: the publisher treats the screenshot artifact
  as untrusted data produced by PR code. It validates file names, PNG
  structure (chunk lengths, CRCs and dimensions), allows only IHDR, IDAT
  and IEND chunks, refuses palette chunks (PLTE) and palette images, and
  requires consecutive IDAT chunks. It requires a complete compressed stream
  with no trailing data, decoding to exactly the size declared by IHDR. Each
  scanline's filter byte must be 0–4. It checks size and count caps,
  rejects symlinks and subdirectories, posts only a fixed notice when
  validation fails, and pushes only to the
  orphan `pr-evidence` branch — then posts the pixels as the author's claim,
  exactly like the text diffs. Validation passing means the files are PNGs
  of a sane size, not that the pixels are truthful. Main's publisher calls
  `ui_evidence.validate_artifact` and `evidence_checks.validate_png`; the
  evidence job uses those same checks from its own tree, so there is no
  separate validator implementation to drift. `tests/test_ui_evidence.py`
  pins the wiring (which script entry points the workflow calls).
- Retention: the `pr-evidence` branch only grows (one directory per head
  SHA). Only added, removed, or changed captures are pushed; unchanged
  captures are listed in the table only, and runs that bring no PNGs push
  nothing at all. Removed captures' before images are pushed and pictured in
  the comment, so reviewers can see what disappeared rather than just a
  "removed" row. The publisher pushes exactly the images the full Web UI
  section pictures: the same function decides both, so files named only by
  dropped entries are not pushed. (When the details don't fit the comment
  budget, the comment falls back to the table, and no images are pictured.)
  Pruning and its trade-off are described in DECISIONS D12, "Retention."
- A PR that changes no output (docs, CI) still gets the comment, reading
  "no output change." That is evidence too.

**Rules**
- **Fixture data only.** Never capture a real house: no live controller
  output, and no screenshot of a real Muse chat, unless it was driven by the
  fixture house. The script refuses to run if
  `HOUSESITTER_LIVE` or `HOUSESITTER_CONFIG` is set, or if
  `~/.config/housesitter/config.json` exists.
- A new module or command adds its scenarios **in the same PR**.
  `tests/test_pr_evidence.py` checks that every scenario runs. Conformance
  fails if a command of an installed built-in module has no scenario.
  The test-only demo module is excluded because evidence runs the
  installed CLI; third-party entry points are also excluded.
- An unexpected change in the evidence counts as a finding in gate 2.
- Optional extra: when a change affects how Muse uses a command, add a
  screenshot of a Muse chat driven by the fixture house, under "Muse
  view" in the PR template.

## Gate 1: automated checks

- ruff, and the full test suite on Python 3.9 and the newest Python.
- The conformance suite and the hygiene scan.
- Test results appear on each `test` job's summary page and in the evidence
  comment's `**Tests:**` line (see Evidence above).
- Automated checks are three workflows. `.github/workflows/ci.yml` ends in
  `ci-ok`, which passes only if `test` and `evidence` both passed or were
  skipped on purpose. `.github/workflows/ci-guard.yml` reports `ci-guard`
  (D16). The `main` ruleset requires both `ci-ok` and `ci-guard`, so neither
  CI nor the guard can be skipped (see `docs/GITHUB.md`).
  `.github/workflows/evidence-publish.yml` publishes the evidence comment;
  it is not a required check and never blocks a merge.
- If CI is red, stop. Don't argue with red CI in a PR description.

## When reviews run

Reviews cost tokens on plans Jon shares with the agents, so they run at
set stages:

| Stage | Review |
|-------|--------|
| Spec or docs only | Gate 4, by a family that did not write it. |
| While coding, and after fixes | Tests, plus one narrow check of the fixes by Claude or Muse, whichever family did not write them. |
| PR ready for Jon | Gate 2 once. Gate 3 once when it applies. Claude or Muse, whichever family did not write the change. |
| Before a release or a new module's first live use | The deep review below, only when Jon says yes. |

Never run a Codex model at `xhigh` or above for a review without Jon's yes
for that review (D51). Lower efforts follow the AGENTS.md table.

## Gate 2: independent agent review

The reviewer gets the **diff, the relevant spec, and AGENTS.md**. It does
not get the author's reasoning or summary. An author who explains the
change pre-loads the conclusion.

Choose a fresh reviewer from a model family other than the author's
(AGENTS.md, "Who does the work", D30). The exception there changes only
who writes the change. Gates 2 and 3 still use a different model family
from the one that actually wrote each part. A small fix written by the
reviewer's family also gets a look from Jon or another model family.

Reviewer brief (use as is, filling in the brackets):

> You are reviewing a change to Muse Housesitter, a read-only data-gathering
> tool for a Raspberry Pi. Read `AGENTS.md`, then `[spec path]`, then the
> diff on branch `[branch]` against `main`. Find correctness bugs, broken
> hard rules, missing tests, and behaviour the tests don't pin. For each
> finding give the file and line, a concrete failing input or scenario, and
> severity (blocker / should-fix / nit). Don't report style that ruff
> already enforces. If you find nothing, say what you checked.

- Blockers and should-fix findings are fixed, or answered in writing.
- A finding the author disputes goes to Jon, not back to the same reviewer.
- After fixes, run one **new**, narrow check of the fixes by a fresh agent
  from a family that did not write them, with the previous findings and
  replies. Don't reuse the old reviewer thread. If
  anything is still open after that, ask Jon.
- The `/code-review` skill can serve as this gate.

## Gate 3: threat and privacy review

Choose a fresh reviewer from a model family other than the author's, or
Jon (AGENTS.md, "Who does the work", D30). The exception changes only who
writes the change; the review rules for each part are the same as gate 2.

Use this checklist. Every item gets *yes*, *no (finding)*, or *n/a (why)*.

**Read-only**
- [ ] Every entry in `http_allow` is a read, or a login/logout that the API needs.
- [ ] No entry is broader than it needs to be (no `.*`, no wildcard methods).
- [ ] Nothing shells out, writes outside the data dir, or opens sockets
      directly. There are two exceptions. One is the dashboard server's
      listening socket (below). The other is the core's handshake-only
      certificate probe in `core/http.py` (D43). It runs only for
      `doctor --check`, dials only a peer an allowed request already
      reached, and sends no application bytes. Module code never opens
      either.

**Secrets**
- [ ] Secrets come only from `ctx.secret`.
- [ ] Secrets are absent from argv, env dumps, logs, exceptions, envelopes, and saved files.
- [ ] The hostile fixture's planted secrets are asserted absent from output,
      saves, and captured logs. The suite scans Python streams and fds 1/2
      during command execution, plus records reaching `housesitter`
      (including default `ctx.log`). Import-time output, threads outliving
      the command, and buffered output after return are outside harness
      capture; the production CLI guard discards them through standard
      streams except for `serve` (ARCHITECTURE §4). Review covers deliberate
      guard bypass through reserved fds (which a module could discover through
      `/proc/self/fd`), guard startup failure, other or non-propagating
      loggers (including `ctx.log` with `propagate=False`), handlers writing
      elsewhere, and leaks beyond exact-substring matching (MODULES §4).
      The guard does not replace the rule that modules log only through
      `ctx.log`; captured text is discarded, never logged.
- [ ] Modules log only through `ctx.log`, as required by Context-only I/O
      (MODULES §3).
- [ ] Auth cookies and tokens are kept in memory only, and logout is called.

**Data leaving the house**
- [ ] Every returned field is in the spec.
- [ ] Identifier fields are marked, and the policy is applied by the core.
- [ ] Upstream fields that are secret-bearing or unnecessary are not
      fetched, or are dropped by allow-list. List them in the PR.
- [ ] Raw dumps (if any) are off by default and stripped of `x_*` and
      secret fields.

**Untrusted input**
- [ ] Device and network names are marked untrusted and capped. The suite
      checks declared untrusted fields; review checks that the declarations
      cover every field that needs them.
- [ ] No upstream string is used in a description, a file path, a regex,
      or a format string.
- [ ] Large or malformed upstream responses fail cleanly: size cap,
      timeout, and a JSON parse error becomes `upstream_unexpected`.

**TLS and auth**
- [ ] TLS is verified by default. `insecure` is explicit and warns on every
      envelope.
- [ ] The account the docs recommend has the least privilege the upstream
      offers (e.g. UniFi View Only).

**Dashboard server** (when it changes)
- [ ] GET and HEAD only. Every other method returns 405.
- [ ] It never contacts upstream, never triggers collection, and opens
      files read-only.
- [ ] The default bind is `127.0.0.1`. Unexpected `Host` headers get 421.
- [ ] No directory listings and no dotfiles.
- [ ] The CSP and other headers match DASHBOARD.md §5 exactly.
- [ ] The front end passes the `hostile` fixture: no script runs, and no
      markup is rendered from data.

**Install surface**
- [ ] Drop-ins are root-owned 644, and `exec` is an absolute path to the
      installed entry point.
- [ ] Nothing the module needs requires sudo at run time.

## Gate 4: spec-vs-code review

The reviewer gets the docs (`README.md`, `AGENTS.md`, `docs/**`, every
`SKILL.md`) and the code. The job is to find every **claim that isn't
true**.

- List every factual claim the docs make about behaviour, such as "returns
  X," "refuses Y," "CI runs Z," or "mode 600." Check each one against the
  code or a test, and mark it *verified (file:line or test name)*, *false*,
  or *unverifiable*.
- Anything false or unverifiable is a finding. Fix the doc or the code.
- Check that every field in the code's `data` output is in the spec table,
  and every spec field is produced. Conformance compares spec tables with
  declarations and checks returned keys, not whether every declared field
  is produced; the reviewer checks coverage, *meanings and units* too.
- Check that SKILL.md's interpretation guidance (ranges, units, caveats)
  matches what the code returns.

This gate exists because the project's first handoff claimed CI, a browser
test, and assets that weren't there.

## Optional: deep red-team review

Consider this step for a new module or any change to http allow-lists,
secrets, identifiers, envelope, storage, drop-ins, install, CI, or
`ci-guard`. If one of these changes used the AGENTS.md exception
(assigned agent unavailable, or a small fix found in review), that is a
strong reason to run this review rather than skip it. The exception does
not waive cross-family review in gates 2–3 or put a low-risk change in scope.

Use a fresh agent from a model family that did not write the change:
for example, Codex for code Muse Spark or Claude wrote; Claude or Muse
Spark for changes Codex wrote. For Codex, use an astra-level GPT model at
`xhigh` effort, or `ultra` for core, `ci-guard`, or install changes. Ask
Jon before every such run: it can use up his ChatGPT limit for hours. The
review is read-only: the reviewer edits nothing. Give it the diff, the
spec, and the findings already handled, so it does not re-report them.

Tell Jon what the review covers and roughly how big it is when you ask.

Handle findings like any gate: `fixed`, `won't fix: <reason>`, or
`not a problem: <reason>`. For bugs, write a failing test first (AGENTS.md,
"Regression first").

Every PR in scope states exactly one line in its description:

- `Deep review: ran (<model>, <effort>), N findings`
- `Deep review: skipped: <reason>`

Out-of-scope PRs omit the line. Nothing in CI checks or enforces the
`Deep review:` line. The author records it, and Jon checks it at sign-off.

This review is optional. It does not replace gates 2–4, and it is not
required for doc-only or other low-risk changes.

## Gate 5: human sign-off

Jon reads the PR, which contains:

1. what changed and why
2. the **before/after evidence** comment (above), and an explanation of
   every changed scenario
3. the gate results with findings and their dispositions
4. what was **not** tested, such as "live controller not available"
5. for a new module, the spec link

Only Jon merges to `main`. Agents don't commit or push without Jon's
explicit instruction for that change.
