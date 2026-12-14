# Organize downloads in Stash

[Stash](https://stashapp.cc) indexes your download folders, but on its own it only sees filenames. `ofscraper stash_sync` fills in the details OF-Scraper already saved (creators, captions, dates, links, and tags) for both OnlyFans and Fansly.

It reads your local databases offline and never contacts OnlyFans or Fansly. Nothing in Stash is changed unless you pass `--apply`, and anything you already edited in Stash is left alone.

## Quick start

1. **Add your download folder to Stash.** In Stash, go to **Settings → Library**, add the folder where OF-Scraper saves your downloads, and click **Scan** so Stash indexes the files. *(Or skip clicking Scan and add `--scan` in step 3.)*
2. **Preview the sync.** Point `stash_sync` at your OF-Scraper profile's `.data` folder to sync all creators at once:
   ```sh
   ofscraper stash_sync ~/.config/ofscraper/main_profile/.data
   ```
   *(On Windows, that's usually `"C:\Users\<you>\.config\ofscraper\main_profile\.data"`. If Stash has a password or runs in Docker, see [Common setups](#common-setups) below for `--api-key` and `--path-map`.)*
3. **Apply it.** Once `to_update` looks right in the preview, run the same command with `--apply`:
   ```sh
   ofscraper stash_sync ~/.config/ofscraper/main_profile/.data --apply
   ```
4. **Refresh Stash.** Your scenes and images will now show their performers, studio, dates, captions, links, and tags. If `not_in_stash` is above 0, check `not_in_stash_sample` in the output—either Stash hasn't scanned that folder yet, or Stash sees the files at a different path (use `--path-map`).

`<profile>/.data` holds one folder per creator with a `user_data.db` inside (Fansly databases sit in a `Fansly` subfolder by default). `python -m ofscraper.commands.stash_sync` works the same way.

## Common setups

Add these flags to the preview and `--apply` commands above when they apply to your setup:

**Stash has a password:** Copy your key from **Settings → Security → API Key** and pass `--api-key` (or set `STASH_API_KEY`):
```sh
ofscraper stash_sync "<profile>/.data" --apply --api-key "YOUR_API_KEY"
```

**Stash runs in Docker:** Stash matches files by exact path. If OF-Scraper saved files under `D:\OnlyFans` and Stash's container mounts that folder at `/data`, pass `--path-map`:
```sh
ofscraper stash_sync "<profile>/.data" --apply --path-map "D:\OnlyFans=/data"
```
`--path-map` can be repeated and also applies to `--scan`. Windows local paths ignore case and `/` vs `\` (`d:/onlyfans=/data` works too); other paths must match exactly. Without it, Stash finds nothing and the output includes a `hint`.

**Let `stash_sync` trigger the Stash scan:** Add `--scan` with `--apply` so Stash scans your download folders and finishes before metadata is written:
```sh
ofscraper stash_sync "<profile>/.data" --apply --scan
```

**Sync one creator instead of everyone:** Pass that creator's `user_data.db` instead of `.data`:
```sh
ofscraper stash_sync "<profile>/.data/some_creator/user_data.db" --apply
```

## Running automatically

OF-Scraper doesn't run `stash_sync` on its own. To sync automatically after every scrape, save a small script and point `script_options.post_script` in `config.json` at its full path (OF-Scraper doesn't expand `~`).

**macOS / Linux** — save `/home/you/.config/ofscraper/sync_stash.sh` and run `chmod +x` on it:
```sh
#!/bin/sh
ofscraper stash_sync "$HOME/.config/ofscraper/main_profile/.data" --apply --scan
```
Then set `"post_script"` in `config.json`:
```json
"script_options": {
  "post_script": "/home/you/.config/ofscraper/sync_stash.sh"
}
```

**Windows** — save `C:\Users\you\.config\ofscraper\sync_stash.bat`:
```bat
@echo off
ofscraper stash_sync "%USERPROFILE%\.config\ofscraper\main_profile\.data" --apply --scan
```
Then set `"post_script"` in `config.json`:
```json
"script_options": {
  "post_script": "C:\\Users\\you\\.config\\ofscraper\\sync_stash.bat"
}
```

*(Add `--api-key` or `--path-map` to the script if you need them, or set `STASH_API_KEY` / `STASH_URL` in your environment.)* You can also run the same command on a schedule (cron or Windows Task Scheduler)—files already up to date are skipped.

## Reading the output

The command prints JSON with per-creator counts:

| Field | Meaning |
|---|---|
| `to_update` / `updated` | Files that would be, or were, updated |
| `up_to_date` | Files that already had everything |
| `not_in_stash` | Files Stash hasn't indexed yet (run `--scan` or check `--path-map`) |
| `not_in_stash_sample` | Sample paths from `not_in_stash` to help spot path mismatches |
| `unsupported_type` | Audio files, which Stash doesn't index |
| `galleries_to_create` / `galleries_created`<br>`galleries_to_update` / `galleries_updated`<br>`galleries_up_to_date` | Fansly galleries, counted the same way |

## What gets synced

| Field | OnlyFans | Fansly |
|---|---|---|
| **Performers** | Creator (with profile link) | Creator (with profile link), plus anyone `@mentioned` in the caption |
| **Studio** | `OnlyFans` | `Fansly` |
| **Date** | Post or message date | Same |
| **Title / Details** | First line of caption / full caption | Same |
| **Code** | Post ID (blank for profile pictures) | Fansly media ID |
| **URL** | Post link (timeline and bought posts; messages have no URL) | `https://fansly.com/post/<id>` for posts, `https://fansly.com/messages/<conversation>` for messages |
| **Tags** | Source (e.g. `OnlyFans Timeline`, `OnlyFans Messages`, `OnlyFans Paid`) | Same with `Fansly`, plus `Fansly Preview` for previews and lowercased `#hashtags` |
| **Gallery** | None | One per post or message holding its images and scenes |

- **Fansly galleries** use the post or message ID as their code and get the same studio, performers, date, title, details, URL, and tags (without `Fansly Preview`). Fansly purchases aren't posts, so they don't get a gallery.
- **Custom studio and tags:** `--studio` and `--tag-prefix` override the defaults, and `--no-tags` disables tags. A custom `--studio` used across both sites in one run is created without a site URL.

## Options

| Option | Use |
|---|---|
| `--apply` | Write to Stash (preview only without it) |
| `--scan` | With `--apply`, have Stash scan download folders first and wait |
| `--url URL` | Stash GraphQL URL (default `http://localhost:9999/graphql`, or `$STASH_URL`) |
| `--api-key KEY` | Stash API key (or `$STASH_API_KEY`) |
| `--path-map LOCAL=STASH` | Remap local paths to Stash paths; repeatable |
| `--organized` | Mark synced items as organized in Stash |
| `--studio`, `--tag-prefix`, `--no-tags` | Override or disable studio and tags |
| `--postgres` | Read PostgreSQL (`$OFSC_DATABASE_URL`) instead of `user_data.db` files |
| `--site`, `--creator` | With `--postgres`: limit to `onlyfans`/`fansly`, or matching creator IDs/usernames |

## With PostgreSQL

If OF-Scraper uses PostgreSQL (see [POSTGRESQL.md](POSTGRESQL.md)), `user_data.db` files stop updating. Pass `--postgres` instead of file paths:

```sh
OFSC_DATABASE_URL=postgresql://user:password@host:5432/database \
  ofscraper stash_sync --postgres --apply
```

- Reads `OFSC_DATABASE_URL` from the shell environment (not `config.json` or `.env` files).
- Syncs both sites by default; filter with `--site onlyfans`/`fansly` or `--creator NAME` (repeatable, matches IDs and current or past usernames in any case).
- Read-only (`USAGE` on each site's schema, `SELECT` on its tables). Passwords are never printed in errors.
- Don't pass file paths together with `--postgres`. Passing file paths while `OFSC_DATABASE_URL` is set still reads those files and prints a reminder.
- Uses the paths recorded where OF-Scraper ran; add `--path-map` if Stash sees them elsewhere.

<details>
<summary>Differences between PostgreSQL and <code>user_data.db</code> files</summary>

| Item | Difference with PostgreSQL |
|---|---|
| **Report `database` field** | Shows `PostgreSQL: onlyfans, creator 123` instead of a file path. |
| **Order** | Site by site (OnlyFans first), sorted by ID. File mode follows folder order. |
| **Time zones** | Dates are returned in UTC, so a date saved in another time zone can shift by a day (which can also change which post's caption is picked when a file is in two posts). |
| **Empty posted dates** | File mode leaves the date blank; PostgreSQL falls back to the media's creation date. |
| **Creator with no saved username** | Named by ID instead of folder name. |
| **Merged databases** | A merged SQLite file combines two creators into one performer; PostgreSQL keeps them separate. |
| **Creators with no files** | Listed with 0 files in file mode; skipped in PostgreSQL mode. |

</details>

## Notes

- **Moved or renamed files:** Only files marked downloaded in OF-Scraper's database are matched, by exact path. Files moved or renamed afterward won't be found.
- **Files posted more than once:** A file in multiple places (e.g. a message and a purchase) gets one Stash item with the earliest date and all of its tags.
- **Performer matching:** Matched by username the way Stash matches names (case-insensitive, checking aliases). If you already made a performer under another name without that username as an alias, a second performer is created—merge them in Stash.
- **Missing URLs on older databases:** OnlyFans messages have no public page, and bought posts only get a post link once your database records the purchase type (re-scanning purchases fills it in). Fansly message links need the conversation ID (re-scanning messages fills it in). The next sync run adds the missing links.
- **`_` and `%` in names:** Stash treats `_` and `%` as wildcards when checking for existing names (`pal_one` collides with `Pal One`). Performers with those characters are created with `OnlyFans` or `Fansly` as disambiguation. Studios have no disambiguation, so a `--studio` name with `_` or `%` stops before touching Stash.
- **Fansly `@mentions`:** Pulled from `@name` in the caption text; OF-Scraper's separate tagged-accounts list isn't read yet.
- **Fansly galleries:** Matched by code (post or message ID) across any studio, as long as the gallery has no URL or a `fansly.com` URL. Moving a gallery to another studio works fine; changing its code causes the next run to create a new one.
