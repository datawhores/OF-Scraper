"""--nfo, or download_options.nfo for every run: an .nfo file next to each
downloaded video, so Jellyfin, Kodi and Emby show the post's caption, date
and creator (cloakedkeys/OF-Scraper-Community#962).

Built from the creator's database, so videos saved by earlier runs get one
too, without fetching anything again. An .nfo already there is kept: it may
have been edited in the media app.
"""

import html
import logging
import os
import pathlib
import re
import xml.etree.ElementTree as ET

import arrow

import ofscraper.db.operations_.media as media_db
import ofscraper.sites as sites
import ofscraper.utils.dry_run as dry_run

log = logging.getLogger("shared")

MAX_TITLE = 80  # letters of the caption used as the title
# characters XML 1.0 can't hold: a file with one fails to parse
NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def write_nfo(username, model_id, **db) -> int:
    """Write the missing .nfo files for the creator's downloaded videos;
    returns how many were written. db: where the database is, for tests
    (db_path); by default the creator's own."""
    if dry_run.active():
        return 0
    try:
        rows = media_db.get_all_medias_sync(
            model_id=model_id, username=username, read_only=True, **db
        )
        texts = media_db.get_post_info(
            model_id=model_id, username=username, read_only=True, **db
        )
    except Exception as E:
        log.warning(
            f"{username}: .nfo files not written, the database can't be read: {E}"
        )
        return 0
    written = 0
    for row in rows:
        path = _video_file(row)
        if not path or path.with_suffix(".nfo").exists():
            continue
        text = (texts.get(row["post_id"]) or {}).get("text")
        try:
            _write(path, username, _plain(text), row["posted_at"] or row["created_at"])
        except Exception as E:  # one file never stops the others or the run
            log.warning(f"{username}: .nfo for {path} not written: {E}")
            continue
        written += 1
    if written:
        log.info(f"{username}: wrote {written} .nfo file{'' if written == 1 else 's'}")
    return written


def _video_file(row):
    """The downloaded video's file, when it's still there; otherwise None."""
    if not row["downloaded"] or str(row["media_type"]).lower() != "videos":
        return None
    if not row["directory"] or not row["filename"]:
        return None
    path = pathlib.Path(row["directory"], row["filename"])
    return path if path.is_file() else None


def _plain(text):
    """The caption as plain text. OnlyFans captions are HTML; Fansly's are
    plain text already, so a "<3 you >" there is what was written."""
    text = text or ""
    if not sites.is_fansly():
        # a <br> or the end of a paragraph is a line break
        text = re.sub(
            r"<br\s*/?>|</(?:p|div|li|h[1-6])>", "\n", text, flags=re.IGNORECASE
        )
        text = html.unescape(re.sub(r"<[^>]*>", "", text))
    return NOT_XML.sub("", text).strip()


def _date(value):
    """YYYY-MM-DD, or None when the database's date can't be read."""
    try:
        return arrow.get(value).format("YYYY-MM-DD") if value else None
    except (ValueError, TypeError, arrow.parser.ParserError):
        return None


def _write(path, username, text, date):
    title = " ".join(text.split())[:MAX_TITLE].strip() or path.stem
    fields = [
        ("title", title),
        ("plot", text),
        ("premiered", _date(date)),
        ("studio", username),
        ("tag", username),
    ]
    movie = ET.Element("movie")
    for tag, value in fields:
        if value:
            ET.SubElement(movie, tag).text = value
    ET.indent(movie)
    # written whole or not at all: a cut-off .nfo would be skipped forever,
    # as the next run only writes the ones that are missing
    nfo = path.with_suffix(".nfo")
    part = nfo.with_name(nfo.name + ".part")
    try:
        ET.ElementTree(movie).write(part, encoding="utf-8", xml_declaration=True)
        os.replace(part, nfo)
    finally:
        part.unlink(missing_ok=True)
