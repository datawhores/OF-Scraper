# Guidance for coding agents

`datawhores/OF-Scraper` is a **public** repository for a Python CLI for OnlyFans and Fansly (including Widevine DRM video). GUI patch fixes go to `cjb900/OF-Scraper-GUI`.

Remotes: `origin` (`datawhores/OF-Scraper`, or a contributor's fork when opening PRs; PRs target `main` on `datawhores/OF-Scraper`).

## Commands
- **Setup:** `uv sync --python 3.15 --extra test --extra postgres` (CI tests Python 3.11 and 3.15.2). Parallel branches use git worktrees (`../ofs-wt/<name>` from `origin/main`) with `PYTHONPATH=.`.
- **Lint (run before every push):**
  - `ruff check`
  - `python scripts/lint/check_blind_except.py` (pass `--update` and commit the lower baseline whenever you remove a blind `except` in `ofscraper/` or an unspecced mock in `test/`)
  - `python scripts/lint/check_global_patches.py` (tests may not patch a shared stdlib module such as `mod.time.sleep` or `sqlite3.connect`; patch the module's own seam, e.g. `sm._sleep`. Pass `--update` and commit the lower baseline whenever you remove one)
  - `python scripts/lint/check_types.py` (pyright; needs `uv sync --extra test --extra postgres`. Only new errors fail; pass `--update` and commit the lower baseline when you fix some)
- **Test:**
  - Single area (most changes): `python -m pytest test/test_<area>*.py`
  - Fast parallel suite (run locally for high-risk areas): `python -m pytest -n auto -m "not slow" test`
  - Full suite (includes subprocess & `ffmpeg` tests): `python -m pytest -n auto test`
- **Rebuild generated reference** (required after changing any CLI option, `config.json` key, `of_env` default, placeholder, or DB column—update `scripts/reference/notes.py` first): `python scripts/reference/build_reference.py`
- **Live CLI smoke test** (profile `main_profile` in `~/.config/ofscraper/`; maintainer accounts are approved for live tests—never edit their `config.json`, use a temp profile or env vars and clean up; logs go to `~/.config/ofscraper/logging/<profile>_<date>/`):
  ```bash
  PYTHONIOENCODING=utf-8 PYTHONPATH=. .venv/Scripts/python -c "from ofscraper.__main__ import main; main()" \
    --action download --posts messages -u <creator> --no-rich -l debug -p normal --force-all --after 2000 -mt images
  ```

## Hard rules
1. **One fix per PR.** Keep diffs minimal and scoped to a single fix or feature, so each PR applies on its own (DRM modules `alt_download.py`, `keyhelpers.py`, `media.py` `license()` included).
2. **Never leak secrets or personal data** in code, commits, issues, or PR text (`auth.json`, cookies, `private_key.pem`, `client_id.bin`, content keys, media, logs, creator usernames—use `"a_creator"`—or home paths like `C:\Users\...` and `/home/...`). Grep staged diffs, commit messages, and PR bodies before every push or post; GitHub edit history retains old versions.
3. **Never merge or push code to `main`.** Open a PR, verify it, state the merge order, and stop unless a maintainer explicitly instructs you to squash-merge named PRs. Exception: `AGENTS.md` and `CLAUDE.md` are committed straight to `main` without a PR.
4. **No AI attribution or session links anywhere.** No `Co-Authored-By`, "generated with/by", `Claude-Session:`, or conversation URLs (`claude.ai/...`) in commits, PRs, issues, or comments. Grep for `claude.ai`, `Co-Authored-By`, and `Generated` before pushing or posting.
5. **Never alter the TLS fingerprint by accident.** `ofscraper/managers/sessionmanager/cert.py` (`ssl_verify: custom`) shapes the ClientHello (`context.options` is *assigned*, not OR-ed, keeping the TLS 1.3 session ID empty). Any SSL/cipher/curve/HTTP-client change must compare before/after ClientHellos captured through the real transport (`httpx` HTTP/2 vs `aiohttp`, not a raw socket; see #110).
6. **Never send OnlyFans credentials to third parties.** `--key-mode cdrm` posts cookies/headers to `OFSC_CDRM_URL` (retired `cdrm-project.com` is blocked). Keep CDRM tests on mocked sessions unless approved against a maintainer-controlled server.
7. **Reuse stdlib/existing dependencies first; ask before adding a package.** Verify current installed APIs rather than guessing. Before proposing a dependency, check license, upkeep, and wheel size; lock strictly via `uv lock -P <package>` (never a blanket upgrade) and prune obsolete `--ignore-vuln` waivers in `.github/workflows/audit.yml`.

## Testing discipline (find real bugs, stay fast)
- **Write the failing behavioral test first:** reproduce bugs through the real entry point using real files on disk, temp SQLite DBs, local HTTP servers, and empty configs—never `inspect.getsource()` or AST text matching. Add cases to the matching `test/test_<area>*.py` module rather than creating single-test files. Skip tests for help text, wording, and trivial UI tweaks.
- **High-risk changes require `pytest -n auto -m "not slow" test` locally:** DB migrations/merges/PostgreSQL, `.part` writes/resumes/moves/collision recovery, lifecycle/shutdown, auth, DRM, TLS fingerprint, and log redaction.
- **Test invariants, properties & backend parity—not just one happy path:**
  - *Filters, sorters, parsers, placeholders/paths, URL classifiers, backoff math:* write `@given(...)` Hypothesis properties (`deadline=None`, bounded `max_examples`; see `test/test_property_invariants.py`) asserting partitions (`yes ∩ no == ∅`, `yes ∪ no == all`), `0`-vs-`None` bounds, order independence, idempotence, backward clock-jump bounds, and `Path.is_relative_to` confinement across NFD/ZWJ Unicode, `{...}` braces, Windows device names, and `.part` truncation.
  - *Stateful disk/DB/config workflows (`verify` apply/undo, `.part` recovery, `auto_update_config`):* assert preview non-mutation, round-trip restoration, double-undo/repeat-migration idempotence (`f(f(x)) == f(x)`), and that `OFSC_*` env fallbacks never persist into rewritten `config.json`. Use `RuleBasedStateMachine` when steps interleave.
  - *Database parity (`ofscraper/db/`):* run multi-step write/upsert/merge scenarios against **both** SQLite and PostgreSQL (`test/db_scenario.py`).
- **Stubs & mocks must fail on typos and signature drift:**
  - *Settings:* use `patch_settings(...)` / `make_settings(...)` (`test/settings_helpers.py` `build_settings`, seeded from `merged_settings()`)—never bare `SimpleNamespace` or `__getattr__ -> None` stub classes (`check_blind_except.py` forbids them). In `of_env.getattr` monkeypatches, forward unknown keys to the real function rather than returning `None`.
  - *Mocks:* always pass `spec_set=` / `spec=` / `wraps=` or `create_autospec(..., spec_set=True)`. Functions wrapped with `@run` or `@operation_wrapper` (`ofscraper/db/operations_/*`) are sync wrappers returning awaitables inside a running loop—mock them with `AsyncMock(spec_set=fn)`, not `create_autospec(fn)`.
- **Fast & parallel-safe by construction (`-n auto`, `filterwarnings = ["error"]`):**
  - *Zero real-clock sleeps for sync:* coordinate with `Event`s, module-local sleep/clock/connect seams (never mutate shared stdlib modules via `mod.time.sleep` or `mod.sqlite3.connect`), short scoped lock timeouts (`timeout=0.05` only inside the contention block), and bare `await pilot.pause()` message flushes in Textual tests (never `pilot.pause(0.02)` loops). Avoid exact millisecond boundary assertions (Windows' coarser clock masks races that fail on Linux CI).
  - *Tag heavy tests `@pytest.mark.slow`:* required on any test spawning a subprocess, running `ffmpeg`, or waiting on OS signals/timers. Pass `-threads 1` to `ffmpeg` in tests and cache deterministic fixture bytes at module scope.
  - *Isolate worker state:* patch `common_globals.current()` (`DownloadContext`), settings, caches, and logger handlers via `monkeypatch` / `try/finally` (never overwrite `common_globals.thread`). Wrap `OFSC_TEST_POSTGRES_URL` with `postgres_live_db.ensure_worker_postgres_url(...)` in every `test_*postgres*_live.py` module. Close all files/SQLite connections (`closing(...)`) so `filterwarnings = ["error"]` stays green.
  - *Standalone scripts & import cycles:* first settings read parses `sys.argv` (set `sys.argv = sys.argv[:1]` before importing `ofscraper`). Import `ofscraper.main.open.load` or `ofscraper.__main__` before leaf modules still inside an import cycle.

## Architecture & runtime gotchas
- **Check [`reference/`](reference/README.md) first** before tracing CLI flags, `config.json` keys, `of_env` defaults, placeholders, hooks, or DB tables.
- **Check sibling modules on every fix:** `timeline`/`archive`/`streams`, `main_download`/`alt_download`/`fansly_stream_download`, `scraper`/`manual`/`check`/`metadata`, and SQLite/PostgreSQL. Extract shared helpers instead of duplicating; when deleting dead code, prune `ofscraper/`, `test/`, and `scripts/lint/*_baseline.json`.
- **Cold imports:** never instantiate `Console()`, Textual apps, thread pools, open files/sockets, or call `settings.get_settings()` / `get_shared_console()` at import time (`test/test_cold_imports.py` enforces this). Thread state through explicit arguments or `DownloadContext`, not `args.*` / `os.environ` / `globals()` mutation.
- **Lifecycles & cancellation:** use `with` / `async with` (never manual `.__aenter__()`). Inside `asyncio.gather`, cancel and `await asyncio.gather(*tasks, return_exceptions=True)` unfinished tasks in an inner `finally:` *before* closing the session or executor. Reset closed handles to `None` in `__exit__`/`__aexit__`, `.close()` non-shared log handlers before clearing `logger.handlers`, and allow closed module pools to recreate lazily.
- **Long-running `--daemon` / `--live-watch` & UI safety:** keep module caches bounded (redact URL tokens by parameter name, not per-token regexes; `@functools.lru_cache(maxsize=...)` on functions only, never methods). Key per-loop objects (`asyncio.Lock`) with `WeakKeyDictionary` on the loop, never `id(loop)`. Keep `Post` properties and `PostCollection` lookups $O(1)$ / cached. Update Textual widgets from threads via `app.call_from_thread(...)` and print via `ofscraper.utils.console`.
- **Config rewrite vs. env fallbacks:** `auto_update_config` rewrites `config.json` from `ofscraper/utils/config/data.py` and `utils/paths/common.py` getters—getters must return only persisted config values; apply `OFSC_*` env fallbacks in `settings.merged_settings`.
- **DRM & `.part` resumes:** `main_download.py` and `alt_download.py` intentionally leave `.part` files on transfer interruption for the next run to resume—keep `.part` intact on failure; `strip_pssh()` neutralizes `pssh` boxes copied by ffmpeg 8+ (#108). `@async_cached_property` getters on `Media` must be `await`ed; use `ofscraper.utils.context.run_async.run` for top-level coroutines.
- **Docker:** `docker compose exec` bypasses `scripts/entry/entrypoint.sh`, so anything required there must be a `Dockerfile` `ENV`. Build locally with `docker buildx build --platform linux/amd64 --load -t ofs:test .` (set `MSYS_NO_PATHCONV=1` in Git Bash on Windows).

## PRs, CI & releases
- **PR hygiene:** use conventional-commit titles (`fix(drm): ...`), link `Fixes #N` when fully resolved, state what was and wasn't tested locally, check `git merge-tree --write-tree origin/<a> origin/<b>` against open PRs, and pass PR bodies via UTF-8 `--body-file` (verify non-empty first). Write generated JSON/text files with `newline="\n"`.
- **CI & releases:** batch follow-up commits rather than retriggering CI repeatedly, and merge ready PRs in groups (squash by default). If a job fails with 0 steps run (`"not acquired by Runner"`), rerun with `gh run rerun <run-id> --failed`. Release tags must be **lightweight** and pushed in only **one** form (`3.15.1` or `v3.15.1`, never both, so PyPI publishing with the `pypi` secret runs once).
