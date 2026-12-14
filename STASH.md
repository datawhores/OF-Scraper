# Organize Your Downloads in Stash

[Stash](https://stashapp.cc) is a self-hosted media library for organizing videos and photos. On its own, Stash only sees your filenames—it doesn't know who posted a file, when it was posted, or what the caption said.

`ofscraper stash_sync` copies that metadata from OF-Scraper's local database into Stash for both **OnlyFans** and **Fansly** downloads.

- **Safe by default:** Without `--apply`, it only shows a preview of what would change.
- **Won't overwrite your edits:** It only fills in blank fields and adds missing performers, studios, tags, and galleries. Anything you've already edited in Stash stays untouched. *(One exception: an invalid Fansly message URL created by older versions is automatically fixed.)*
- **Completely offline:** It only reads your local OF-Scraper database and talks to your local Stash server. It never connects to OnlyFans or Fansly.

---

## Quick Start

Passing your profile's `.data` folder syncs **all creators in that profile at once**—this is the easiest way to do your initial sync (and future full syncs).

1. **Start Stash** and make sure it has scanned your download folders.
   *(Or add `--scan` in Step 3 to have Stash scan them automatically before syncing.)*
2. **Run a dry-run preview** to check what would be updated:
   ```sh
   ofscraper stash_sync "<profile>/.data"
   ```
3. **Apply the changes** once the preview looks right:
   ```sh
   ofscraper stash_sync "<profile>/.data" --apply
   ```

> **Tip:** Replace `<profile>/.data` with the path to your OF-Scraper profile's `.data` folder (for example `~/.config/ofscraper/main_profile/.data` on macOS/Linux, or `C:\Users\<you>\.config\ofscraper\main_profile\.data` on Windows). That folder contains one subfolder per creator, each with a `user_data.db` file. Fansly databases are stored in a `Fansly` subfolder under `.data` by default.
>
> You can also run `python -m ofscraper.commands.stash_sync` in place of `ofscraper stash_sync`.

---

## Common Setups

### If your Stash server has a password
Grab your API key in Stash under **Settings → Security → API Key**, then pass it with `--api-key` (or set the `STASH_API_KEY` environment variable):
```sh
ofscraper stash_sync "<profile>/.data" --apply --api-key "YOUR_API_KEY"
```

### If Stash runs in Docker (different folder paths)
Stash matches files by their exact path. If OF-Scraper saves files to one path on your computer (e.g., `D:\OnlyFans`) and Stash sees that same folder at a different path inside Docker (e.g., `/data`), map them with `--path-map`:

```sh
ofscraper stash_sync "<profile>/.data" --apply --path-map "D:\OnlyFans=/data"
```

- You can pass `--path-map` more than once if you have multiple download folders.
- For Windows paths, case and slash direction don't matter (`d:/onlyfans=/data` works too). On macOS/Linux, paths must match exactly.
- `--path-map` also applies to `--scan`.
- If you forget `--path-map`, Stash won't find any files—the output will include a `hint` telling you so, and nothing will be created.

### Auto-scanning new files before syncing
Add `--scan` alongside `--apply` to tell Stash to scan your download folders and wait for the scan to finish before syncing metadata:
```sh
ofscraper stash_sync "<profile>/.data" --apply --scan
```

### Syncing just one creator
If you only want to sync a single creator instead of everyone in your profile, pass that creator's `user_data.db` file directly:
```sh
ofscraper stash_sync "<profile>/.data/some_creator/user_data.db" --apply
```

---

## Reading the Output

`stash_sync` prints a JSON summary for each creator so you can see exactly what happened:

| Field | What it means |
|---|---|
| `to_update` / `updated` | Files that would be updated (preview) or were updated (`--apply`) |
| `up_to_date` | Files that already have all their metadata in Stash |
| `not_in_stash` | Downloaded files Stash hasn't indexed yet—run a Stash scan (or `--scan`), or check `--path-map` |
| `not_in_stash_sample` | A few example paths from `not_in_stash` to help you spot path mismatches |
| `unsupported_type` | Audio files, which Stash doesn't index |
| `galleries_to_create` / `galleries_created`<br>`galleries_to_update` / `galleries_updated`<br>`galleries_up_to_date` | Fansly galleries, counted the same way |

---

## What Gets Copied Into Stash

| Stash Field | OnlyFans | Fansly |
|---|---|---|
| **Performers** | The creator (with a link to their OnlyFans page) | The creator (with a link to their Fansly page), plus anyone `@mentioned` in the caption |
| **Studio** | `OnlyFans` | `Fansly` |
| **Date** | Post or message date | Same |
| **Title** | First line of the caption | Same |
| **Details** | Full caption | Same |
| **Code** | Post ID *(blank for profile pictures)* | Fansly media ID |
| **URL** | Link to the post *(timeline and bought posts; messages have no public URL)* | `https://fansly.com/post/<id>` for posts; `https://fansly.com/messages/<conversation>` for messages |
| **Tags** | Source of the file (e.g., `OnlyFans Timeline`, `OnlyFans Messages`, `OnlyFans Paid`) | Same with `Fansly`, plus `Fansly Preview` for previews and lowercased `#hashtags` from the caption |
| **Gallery** | *(Not used)* | One gallery per post or message grouping its images and scenes |

### Customizing studios and tags
- Use `--studio "My Studio"` and `--tag-prefix "OF "` to override the default studio name and tag prefix.
- Use `--no-tags` to skip adding tags altogether.
- If you pass a custom `--studio` while syncing both OnlyFans and Fansly in the same run, that studio is created without a site URL.

### Fansly galleries
Each Fansly post or message gets its own gallery with the post/message ID as its code, plus the same studio, performers, date, title, details, URL, and tags (excluding `Fansly Preview`). Fansly purchases aren't posts, so purchased files don't get a gallery.

---

## All Options

| Option | Description |
|---|---|
| `--apply` | Write changes to Stash (without this, runs as a dry-run preview) |
| `--scan` | With `--apply`, have Stash scan your download folders first and wait for it to finish |
| `--url URL` | Stash GraphQL URL (default: `http://localhost:9999/graphql`, or `$STASH_URL`) |
| `--api-key KEY` | Stash API key if authentication is enabled (or `$STASH_API_KEY`) |
| `--path-map LOCAL=STASH` | Translate local file paths to Stash's paths (e.g. for Docker); repeatable |
| `--organized` | Also mark synced items as **Organized** in Stash |
| `--studio NAME` | Override the default studio name (`OnlyFans` / `Fansly`) |
| `--tag-prefix PREFIX` | Override the default tag prefix (`OnlyFans ` / `Fansly `) |
| `--no-tags` | Don't add any tags |
| `--postgres` | Read from PostgreSQL (`$OFSC_DATABASE_URL`) instead of `user_data.db` files |
| `--site SITE` | With `--postgres`, sync only `onlyfans` or `fansly` |
| `--creator NAME` | With `--postgres`, sync only creators matching an ID or username; repeatable |

---

## Using PostgreSQL

If you configured OF-Scraper to store its database in PostgreSQL (see [POSTGRESQL.md](POSTGRESQL.md)), your local `user_data.db` files are no longer updated. Pass `--postgres` instead of file paths:

```sh
OFSC_DATABASE_URL=postgresql://user:password@host:5432/database \
  ofscraper stash_sync --postgres --apply
```

- **Environment variable required:** `stash_sync` reads `OFSC_DATABASE_URL` directly from your shell environment—it does not read `config.json` or OF-Scraper's `.env` files.
- **Filter what gets synced:** By default, all creators across both sites are synced. Narrow it down with `--site onlyfans` / `--site fansly` or `--creator NAME` (repeatable; matches creator IDs and current or past usernames, case-insensitive).
- **Read-only:** `stash_sync` only reads from PostgreSQL (`USAGE` on each site's schema and `SELECT` on its tables). Your database password is never printed in error messages.
- **Paths & Docker:** Paths come from where OF-Scraper ran. If Stash sees them at a different path, add `--path-map`.
- **Don't mix modes:** Passing both file paths and `--postgres` is not allowed. Passing file paths while `OFSC_DATABASE_URL` is set still reads those files (and prints a reminder).

<details>
<summary>Minor differences between PostgreSQL and <code>user_data.db</code> files</summary>

| Item | Difference with PostgreSQL |
|---|---|
| **Report `database` field** | Shows site and creator ID (`PostgreSQL: onlyfans, creator 123`) instead of a file path. |
| **Processing order** | Runs one site at a time (OnlyFans first), sorted by creator ID. File mode follows folder order. |
| **Time zones** | PostgreSQL returns timestamps in UTC, so a date saved in another time zone can shift by a day (which can also affect which post's caption wins when a file appears in two posts). |
| **Empty posted dates** | File mode leaves the Stash date blank; PostgreSQL falls back to the media's creation date. |
| **Creator with no saved username** | Named by creator ID instead of the folder name. |
| **Merged databases** | A single merged SQLite file containing two creators combines them under one performer; PostgreSQL keeps each creator separate. |
| **Creators with no media** | Listed with 0 files in file mode; skipped in PostgreSQL mode. |

</details>

---

## Troubleshooting & Good to Know

- **Moved or renamed files won't match:** Only files OF-Scraper recorded as downloaded are synced, matched by their exact path. If you moved or renamed files after downloading, `stash_sync` won't find them.
- **Files posted more than once:** If the same file appears in multiple places (e.g., a message and a paid post), it becomes one item in Stash using the earliest date and combining all of its tags.
- **Duplicate performers:** Performers are matched by username the same way Stash does (case-insensitive, including aliases). If you already created a performer under a different name without adding their OnlyFans/Fansly username as an alias, `stash_sync` will create a second performer—you can merge them in Stash.
- **Missing URLs on older downloads:**
  - *OnlyFans purchases:* OnlyFans messages have no public URL. Bought posts get their post URL only if your database recorded the purchase type; older databases won't have it until you re-scan purchases, after which the next `stash_sync` run will fill the URL in.
  - *Fansly messages:* Message URLs need the conversation ID. Older databases won't have it until a messages scan fills it in, after which the next `stash_sync` run will add the link.
- **Underscores (`_`) and percent signs (`%`) in names:** Stash treats `_` and `%` as wildcards when checking for duplicate names (so `pal_one` can collide with `Pal One`). For performers, `stash_sync` handles this automatically by adding `OnlyFans` or `Fansly` as the disambiguation. Studios don't support disambiguation, so passing a `--studio` name with `_` or `%` will stop before changing anything—choose a name without those characters.
- **Fansly `@mentions`:** Mentioned performers are extracted from `@username` in the caption text (OF-Scraper's separate tagged-accounts list isn't read yet).
- **Moving or editing Fansly galleries:** `stash_sync` matches existing Fansly galleries by their code (the post or message ID) across any studio, as long as the gallery has no URL or a `fansly.com` URL. You can freely move a gallery to another studio, but changing its code will cause the next sync to create a new gallery.
