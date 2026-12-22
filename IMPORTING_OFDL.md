# Import the download history from OF-DL

OF-DL has been discontinued. This command copies its history into the scraper's databases, so that the scraper doesn't download everything again.

It works offline. OF-DL's own files are only read.

## Run it

1. Close the scraper.
2. Preview what would be added. `<OF-DL folder>` is the folder that holds `__user_data__`:
   ```sh
   ofscraper import_ofdl "<OF-DL folder>"
   ```
3. Add it:
   ```sh
   ofscraper import_ofdl "<OF-DL folder>" --apply
   ```

`python -m ofscraper.commands.import_ofdl` also works.

The scraper's databases are looked for in the main profile's folder (`~/.config/ofscraper/main_profile/.data`). Give `--data-dir` if yours are elsewhere.

The JSON report lists each creator:

| Field | Meaning |
|---|---|
| `new_database` | The scraper had no database for this creator, so one is made |
| `media_added`, `posts_added`, ... | Rows the scraper didn't have |
| `marked_downloaded` | Media that won't be downloaded again |
| `already_downloaded` | Media on disk that the scraper has downloaded itself; its own record is kept |
| `not_marked` | Media OF-DL had downloaded that aren't marked, by reason. The scraper will download these again |
| `backup` | The copy made of the database before it was changed |

`skipped` lists the creators left out, and why.

## What it does

- **Creators are matched by account ID,** not by username. OF-DL keeps the IDs in `users.db`. If it has none for a creator, give it with `--id USERNAME ID`.
- **A file must be there to count.** A media is marked downloaded only when its file is on disk with the recorded name and size.
- **The scraper's own records are kept.** Nothing it has downloaded is unmarked, and its posts keep their text.
- **All or nothing for each creator.** If something fails, that creator's database is left as it was.
- **It can be run again.** Nothing is added twice.

## Files

The files stay where OF-DL saved them, and the database records that place. Keep the OF-DL folder until you have moved them.

To move them into the scraper's own folders and names, run [`rename_to_format`](RENAMING_FILES.md) on each creator afterwards.

If you moved the files since OF-DL saved them, say where they are now: `--path-map "D:/old/place=E:/new/place"`. Folders recorded relative to OF-DL's folder are found without it when the whole folder was moved.

## Limits

- **PostgreSQL:** the command works on `user_data.db` files only.
- **Data folders not laid out by ID:** if your `metadata` setting names the folders otherwise, only creators the scraper already has a database for are imported. Run the scraper on the others once first.
