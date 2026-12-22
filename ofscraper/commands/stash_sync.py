"""Copy downloaded media's OnlyFans and Fansly details into Stash; preview unless --apply.

Reads model databases (user_data.db) offline and talks only to Stash's GraphQL
API. Each downloaded file is looked up in Stash by path; empty fields are filled
in and the creator, studio and tags are added. Fansly posts and messages also
get a gallery each. Nothing set in Stash is overwritten or removed, so running
it again changes nothing. The one exception is the wrong Fansly message link
earlier versions added, which is replaced.

With --postgres the rows come from the PostgreSQL database OFSC_DATABASE_URL
names, in place of user_data.db files (see POSTGRESQL.md). It is only read.
"""

import argparse
import html
import json
import ntpath
import os
import posixpath
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from contextlib import closing

import ofscraper.db.creator_rows as creator_rows
import ofscraper.db.postgres as postgres
from ofscraper.sites import AmbiguousDatabaseSite
from ofscraper.sites.fansly.constants import ORIGIN as FANSLY_ORIGIN
from ofscraper.sites.fansly.normalize import hashtags
from ofscraper.utils.string import html_lines

DEFAULT_URL = "http://localhost:9999/graphql"
# the environment variables main() reads (doctor --online reads them too)
URL_ENV, API_KEY_ENV = "STASH_URL", "STASH_API_KEY"
ONLYFANS, FANSLY = "onlyfans", "fansly"
# per site: default studio and tag prefix, and the studio's and a creator's links
SITES = {
    ONLYFANS: {
        "label": "OnlyFans",  # disambiguation for a performer whose name Stash would refuse
        "studio": "OnlyFans",
        "tag_prefix": "OnlyFans ",
        "studio_url": "https://onlyfans.com",
        "creator_url": "https://onlyfans.com/{}",
    },
    FANSLY: {
        "label": "Fansly",
        "studio": "Fansly",
        "tag_prefix": "Fansly ",
        "studio_url": FANSLY_ORIGIN,
        "creator_url": FANSLY_ORIGIN + "/{}",
    },
}
# @username in a Fansly caption; not part of an e-mail address
MENTION_RE = re.compile(r"(?<![\w.@])@([A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?)")
# Tables holding a post's text, in order of preference
TEXT_TABLES = ("posts", "messages", "stories", "others", "products")
# OnlyFans media types Stash indexes, and the query that finds them
KINDS = {"Videos": "scene", "Images": "image"}
# said when the command is given files while PostgreSQL is on (#631)
FILES_NOTICE = (
    f"PostgreSQL is on ({postgres.URL_KEY} is set), but stash_sync works on the"
    " user_data.db files it was given, not PostgreSQL. They hold nothing"
    " scraped since PostgreSQL was turned on. To read PostgreSQL, give"
    " --postgres in place of the files. See POSTGRESQL.md."
)


class StashError(Exception):
    pass


class StashClient:
    def __init__(self, url=DEFAULT_URL, api_key=None, timeout=60):
        self.url = url
        self.api_key = api_key
        self.timeout = timeout

    def call(self, query, variables=None, retries=5, wait=1.0):
        # Stash's database is briefly locked while it scans or generates
        # previews; those errors pass, so retry them
        for attempt in range(retries + 1):
            try:
                return self._call(query, variables)
            except StashError as e:
                if "database is locked" not in str(e) or attempt == retries:
                    raise
                time.sleep(wait * (attempt + 1))

    def _call(self, query, variables=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["ApiKey"] = self.api_key
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        request = urllib.request.Request(self.url, body, headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = json.load(response)
        except urllib.error.HTTPError as e:
            raise StashError(f"{self.url}: HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from e
        except urllib.error.URLError as e:
            raise StashError(f"can't reach Stash at {self.url}: {e.reason}") from e
        if data.get("errors"):
            raise StashError("; ".join(err.get("message", str(err)) for err in data["errors"]))
        return data["data"]


# --- reading model databases ---------------------------------------------
# A creator's rows come from a user_data.db or from PostgreSQL, and are asked
# for the same way from both (see creator_rows)


def clean_text(text):
    """OnlyFans captions are HTML; return plain text with line breaks kept."""
    if not text:
        return ""
    # a <br> or the start or end of a paragraph, div, list item or heading
    # ends a line, as a post's --text file reads it (utils/text.py file_text)
    text = html.unescape(html_lines(text))
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def make_title(text, limit=100):
    first = next((line for line in text.splitlines() if line.strip()), "")
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


def site_of(database):
    """Read the database site, including files saved before site flags."""
    with closing(creator_rows.FileRows(database)) as rows:
        return rows.site


def read_model(database, site=ONLYFANS):
    """Return the model's username and its downloaded media, grouped by file path."""
    with closing(creator_rows.FileRows(database)) as rows:
        return read_rows(rows, site)


def read_rows(rows, site=ONLYFANS):
    """read_model for a creator's rows that are open: a user_data.db's or PostgreSQL's."""
    tables = rows.tables()
    username = None
    if "profiles" in tables:
        # A creator can return to a name saved earlier. Legacy files only have row IDs.
        seen = "last_seen_at" if "last_seen_at" in rows.columns("profiles") else "NULL"
        profiles = rows.select("profiles", ["username", "id", seen])
        if profiles:
            username = max(
                profiles, key=lambda row: (sqlite_order(row[2] or None), sqlite_order(row[1]))
            )[0]

    # a bought message is saved in posts too, under the message's ID
    message_ids = (
        {str(r[0]) for r in rows.select("messages", ["post_id"])} if "messages" in tables else set()
    )
    texts = {}
    for table in reversed(TEXT_TABLES):  # earlier tables win
        if table in tables:
            for post_id, text in rows.select(table, ["post_id", "text"]):
                if text or str(post_id) not in texts:
                    texts[str(post_id)] = (table, text)
    # Newer databases record what a purchase was (posts.purchase_type, OnlyFans)
    # and a message's conversation (messages.group_id, Fansly). Databases are
    # opened read-only and not upgraded, so a missing column counts as empty.
    purchase_types = optional_column(rows, tables, "posts", "purchase_type")
    group_ids = optional_column(rows, tables, "messages", "group_id")

    media_columns = rows.columns("medias")
    date_col = "posted_at" if "posted_at" in media_columns else "created_at"
    preview_col = "preview" if "preview" in media_columns else "0"
    media = rows.select(
        "medias",
        ["media_id", "post_id", "directory", "filename", "api_type", "media_type",
         f"COALESCE({date_col}, created_at)", preview_col],
        "downloaded = TRUE AND filename IS NOT NULL AND filename != ''",
    )

    files = {}
    for media_id, post_id, directory, filename, api_type, media_type, posted, preview in media:
        path = os.path.join(directory or "", filename)
        entry = files.setdefault(
            path,
            {"path": path, "media_type": media_type, "api_types": set(), "posts": [],
             "media_ids": {}, "sources": {}, "preview": False},
        )
        if api_type:
            entry["api_types"].add(api_type)
        post_id = str(post_id) if post_id is not None else None
        entry["posts"].append((posted or "", post_id))
        entry["media_ids"].setdefault(post_id, str(media_id) if media_id is not None else None)
        if api_type:
            entry["sources"].setdefault(post_id, set()).add(api_type)
        entry["preview"] = entry["preview"] or bool(preview)

    for entry in files.values():
        if site == FANSLY:
            entry["meta"] = describe_fansly(entry, texts, username, group_ids)
            entry["galleries"] = fansly_galleries(entry, texts, username, group_ids)
        else:
            entry["meta"] = describe(entry, texts, username, message_ids, purchase_types)
    return username, list(files.values())


def sqlite_order(value):
    """Where SQLite's ORDER BY puts a value: nothing, numbers, text, the rest."""
    if value is None:
        return (0, 0)
    if isinstance(value, (int, float)):
        return (1, value)
    if isinstance(value, str):
        return (2, value)
    return (3, bytes(value))


def optional_column(rows, tables, table, column):
    """{post_id: value} for the rows where this column is set; {} if it doesn't exist."""
    if table not in tables or column not in rows.columns(table):
        return {}
    return {
        str(post_id): value
        for post_id, value in rows.select(table, ["post_id", column], f"{column} IS NOT NULL")
        if value
    }


def read_creators(creators):
    """Read each creator's rows, closing them as it goes: what sync works from."""
    models = []
    skipped = []
    for rows in creators:
        with closing(rows):
            try:
                site = rows.site
            except AmbiguousDatabaseSite as error:
                skipped.append({"database": rows.name, "skipped": str(error)})
                continue
            if site not in SITES:
                skipped.append({"database": rows.name, "skipped": f"{site} database; this site isn't supported"})
                continue
            username, files = read_rows(rows, site)
        models.append((rows, site, username, files))
    return models, skipped


def describe(entry, texts, username, message_ids=frozenset(), purchase_types=None):
    """The Stash fields this file should have, from its earliest post with text."""
    posts = sorted(entry["posts"])
    posted, post_id = posts[0]
    table, text = None, ""
    for _, pid in posts:
        table, raw = texts.get(pid, (None, None))
        if raw:
            post_id, text = pid, clean_text(raw)
            break
    # Profile pictures and headers store a hash where the post ID would be
    code = post_id if post_id and post_id.isdigit() else None
    meta = {"code": code, "details": text or None, "title": make_title(text) or None}
    if re.match(r"\d{4}-\d{2}-\d{2}", posted or ""):
        meta["date"] = posted[:10]
    # A bought message has no public page, so it gets no link. A purchase is
    # linked only when the database records it as a post; without a purchase
    # type it can't be told apart from a message
    bought_post = (purchase_types or {}).get(post_id) == "post"
    is_post = post_id not in message_ids and (bought_post or not bought_only(entry, post_id))
    if table == "posts" and is_post and username and code:
        meta["url"] = f"https://onlyfans.com/{post_id}/{username}"
    return meta


def plain_text(text):
    """Fansly captions are plain text; trim each line.

    The style codes come off when a post is scanned (normalize._item_dict), so
    they aren't removed again here: that would turn an escaped "\\*sale\\*",
    saved as "*sale*", into "sale". Rows saved before then are rewritten by a
    --metadata run.
    """
    return "\n".join(line.strip() for line in (text or "").splitlines()).strip()


def mentions(text, username=None):
    """@usernames in a caption, in order, without repeats or the creator."""
    out = []
    seen = {(username or "").lower()}
    for name in MENTION_RE.findall(text or ""):
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def bought_only(entry, post_id):
    """Whether this file was recorded under this ID only as a purchase.

    Purchases are saved in the posts table, with responsetype Paid; on
    Fansly their ID is the bought item's own, and on OnlyFans a bought
    message keeps the message's ID. Neither is a post with a page.
    """
    return entry["sources"].get(post_id) == {"Paid"}


def fansly_post_meta(post_id, posted, texts, username, bought=False, group_ids=None):
    """Fields shared by a Fansly file and its post's gallery."""
    table, raw = texts.get(post_id, (None, None))
    text = plain_text(raw)
    meta = {"details": text or None, "title": make_title(text) or None}
    if re.match(r"\d{4}-\d{2}-\d{2}", posted or ""):
        meta["date"] = posted[:10]
    if not bought and post_id and post_id.isdigit():
        if table == "posts":
            meta["url"] = f"{FANSLY_ORIGIN}/post/{post_id}"
        # A message's page is its conversation's, whose id older rows don't have
        elif table == "messages" and str((group_ids or {}).get(post_id) or "").isdigit():
            meta["url"] = f"{FANSLY_ORIGIN}/messages/{group_ids[post_id]}"
            # Earlier versions added .../<conversation>/<message>, which isn't a
            # Fansly page; that exact link is replaced, any other is kept
            meta["replaces"] = f"{meta['url']}/{post_id}"
    meta["hashtags"] = hashtags(raw)
    # posts.mentions keeps Fansly's accountMentions list as sent, but no tagged
    # post has been seen yet, so which field holds the username isn't known;
    # until it is, mentions come from @name in the caption only
    meta["mentions"] = mentions(raw, username)
    return meta


def describe_fansly(entry, texts, username, group_ids=None):
    """A Fansly file's fields, from its earliest post with text; the code is the media ID."""
    posts = sorted(entry["posts"])
    posted, post_id = posts[0]
    for when, pid in posts:
        if texts.get(pid, (None, None))[1]:
            posted, post_id = when, pid
            break
    meta = fansly_post_meta(post_id, posted, texts, username, bought_only(entry, post_id), group_ids)
    meta["code"] = entry["media_ids"].get(post_id)
    return meta


def fansly_galleries(entry, texts, username, group_ids=None):
    """One gallery per Fansly post or message holding this file, keyed by its ID.

    Purchases aren't posts (their "post ID" is the item's own ID), so they get none.
    """
    out = {}
    for posted, post_id in sorted(entry["posts"]):
        table = texts.get(post_id, (None, None))[0]
        if table not in ("posts", "messages") or post_id in out or bought_only(entry, post_id):
            continue
        meta = fansly_post_meta(post_id, posted, texts, username, group_ids=group_ids)
        meta["code"] = post_id
        meta["title"] = meta["title"] or f"Fansly {table[:-1]} {post_id}"
        meta["sources"] = sorted(entry["sources"].get(post_id, ()))
        out[post_id] = meta
    return out


# --- Stash -------------------------------------------------------------------

FIELDS = "id title details date code urls organized studio { id } performers { id } tags { id } galleries { id }"
GALLERY_FIELDS = "id title details date code urls organized studio { id } performers { id } tags { id }"
FIND_GALLERY = (
    "query($code: String!) { findGalleries(gallery_filter: {code: {value: $code, modifier: EQUALS}}, "
    f"filter: {{per_page: -1}}) {{ galleries {{ {GALLERY_FIELDS} }} }} }}"
)
FIND = {
    "scene": f"query($path: String!) {{ findScenes(scene_filter: {{path: {{value: $path, modifier: EQUALS}}}}, filter: {{per_page: -1}}) {{ scenes {{ {FIELDS} files {{ path }} }} }} }}",
    "image": f"query($path: String!) {{ findImages(image_filter: {{path: {{value: $path, modifier: EQUALS}}}}, filter: {{per_page: -1}}) {{ images {{ {FIELDS} visual_files {{ ... on ImageFile {{ path }} ... on VideoFile {{ path }} }} }} }} }}",
}
UPDATE = {
    "scene": "mutation($input: SceneUpdateInput!) { sceneUpdate(input: $input) { id } }",
    "image": "mutation($input: ImageUpdateInput!) { imageUpdate(input: $input) { id } }",
    "gallery": "mutation($input: GalleryUpdateInput!) { galleryUpdate(input: $input) { id } }",
}
CREATE_GALLERY = "mutation($input: GalleryCreateInput!) { galleryCreate(input: $input) { id } }"


def find_gallery(client, code, urls=()):
    """The Fansly gallery with this code (a post or message ID), in any studio, or None.

    The user may move a gallery to another studio, or run with another
    --studio, so the studio isn't checked. A gallery is only taken if it has
    no links or a fansly.com one, so one from another site with the same code
    is left alone. One with one of urls (this post's links, best first) is preferred.
    """

    def fansly_or_unlinked(gallery):
        hosts = [urllib.parse.urlsplit(u or "").hostname or "" for u in gallery.get("urls") or []]
        return not hosts or any(h == "fansly.com" or h.endswith(".fansly.com") for h in hosts)

    found = [
        g for g in client.call(FIND_GALLERY, {"code": code})["findGalleries"]["galleries"]
        if g.get("code") == code and fansly_or_unlinked(g)
    ]
    for url in urls:
        for g in found:
            if url in (g.get("urls") or []):
                return g
    return found[0] if found else None


def find_item(client, kind, path):
    data = client.call(FIND[kind], {"path": path})
    items = data["findScenes"]["scenes"] if kind == "scene" else data["findImages"]["images"]
    for item in items:
        files = item.get("files") or item.get("visual_files") or []
        if any(f.get("path") == path for f in files):
            return item
    return None


def find_or_create(client, entity, name, apply, extra=None, disambiguation=None):
    """Return the ID of the studio, tag or performer with this exact name.

    In preview mode a missing one isn't created and None is returned.
    disambiguation is given to a new performer whose name Stash would
    otherwise refuse (see below).
    """
    plural = {"studio": "Studios", "tag": "Tags", "performer": "Performers"}[entity]
    alias_field = "alias_list" if entity == "performer" else "aliases"

    def lookup(field):
        query = (
            f"query($name: String!) {{ find{plural}({entity}_filter: {{{field}: {{value: $name, modifier: EQUALS}}}}) "
            f"{{ {plural.lower()} {{ id name {alias_field} }} }} }}"
        )
        return client.call(query, {"name": name})[f"find{plural}"][plural.lower()]

    # Stash names are unique ignoring case (and a tag's aliases count too), so
    # an existing one in another case or under an alias is the one to use;
    # creating it would be refused
    key = name.lower()
    found = lookup("name")
    for match in found:
        if match["name"] == name:
            return match["id"]
    for match in found:
        if (match.get("name") or "").lower() == key:
            return match["id"]
    aliased = lookup("aliases")
    for match in aliased:
        if key in [(a or "").lower() for a in match.get(alias_field) or []]:
            return match["id"]
    # Stash's EQUALS is SQL LIKE, so "_" and "%" in a name match any character,
    # and it checks a new performer's or studio's name that way: "pal_one" is
    # refused while "Pal One" exists. A performer can be told apart with a
    # disambiguation, and is then found again by its exact name; a studio can't,
    # so that's an error in preview too.
    if entity == "studio" and (found or aliased):
        clash = ", ".join(repr(m["name"]) for m in found + aliased)
        raise StashError(
            f"Stash won't create the studio {name!r}: it reads '_' and '%' in a name as wildcards, "
            f"so the name clashes with {clash}. Use another --studio, or that studio's name."
        )
    if not apply:
        return None
    extra = dict(extra or {})
    if entity == "performer" and found and disambiguation:
        extra["disambiguation"] = disambiguation
    kind = entity[0].upper() + entity[1:]
    mutation = f"mutation($input: {kind}CreateInput!) {{ {entity}Create(input: $input) {{ id }} }}"
    return client.call(mutation, {"input": {"name": name, **extra}})[f"{entity}Create"]["id"]


def plan(item, meta, performer_ids, studio_id, tag_ids, organized=False, gallery_ids=()):
    """Changes to make to a Stash item: empty fields filled, IDs added.

    An ID of None (not created yet in preview mode) still counts as a change.
    """
    changes = {}
    for field in ("title", "details", "date", "code"):
        if meta.get(field) and not item.get(field):
            changes[field] = meta[field]
    urls = item.get("urls") or []
    kept = [u for u in urls if u != meta.get("replaces")]
    if meta.get("url") and meta["url"] not in kept:
        kept.append(meta["url"])
    if kept != urls:
        changes["urls"] = kept
    if not item.get("studio"):
        changes["studio_id"] = studio_id
    for field, key, ids in (("performers", "performer_ids", performer_ids), ("tags", "tag_ids", tag_ids),
                            ("galleries", "gallery_ids", gallery_ids)):
        have = [x["id"] for x in item.get(field) or []]
        new = [x for x in dict.fromkeys(ids) if x not in have]
        if new:
            changes[key] = have + new
    if organized and not item.get("organized"):
        changes["organized"] = True
    return changes


def is_windows_path(path):
    """A drive (C:) or UNC (\\\\server\\share) path, on any OS."""
    return bool(re.match(r"[A-Za-z]:", path)) or path[:2] in ("\\\\", "//", "\\/", "/\\")


def windows_key(path):
    # Windows paths ignore case, and either slash separates folders
    return path.replace("/", "\\").lower()


def map_path(path, mappings):
    # Either separator ends the prefix, whatever the OS: the database may hold
    # Windows paths while this runs elsewhere, e.g. beside Stash in Docker
    for local, remote in mappings:
        prefix = local.rstrip("\\/")
        head, rest = path[: len(prefix)], path[len(prefix):]
        if is_windows_path(prefix):
            same = windows_key(head) == windows_key(prefix)
        else:
            same = head == prefix
        if same and (rest == "" or rest[0] in "\\/"):
            mapped = remote.rstrip("\\/") + rest
            if is_windows_path(remote) and "\\" in remote:
                return mapped.replace("/", "\\")
            return mapped.replace("\\", "/")
    return path


def _mapped_models(models, mappings):
    """Resolve each file once for both the scan and the exact path lookup."""
    mappings = tuple(mappings)
    if any(not local.strip() or not remote.strip() for local, remote in mappings):
        raise StashError("--path-map needs a local folder and a Stash folder")
    return [
        (rows, site, username, [(entry, map_path(entry["path"], mappings)) for entry in files])
        for rows, site, username, files in models
    ]


def _scan_folders(models):
    """Scan only the folders containing mapped files, in Stash's path syntax.

    Only the files that are synced: audio has no Stash item, and a
    downloaded audio row may record no folder at all.
    """
    folders = set()
    for _, _, _, files in models:
        for entry, path in files:
            if entry["media_type"] not in KINDS:
                continue
            paths = ntpath if is_windows_path(path) else posixpath
            folder = paths.dirname(path)
            if not folder.strip():
                raise StashError("A file has no Stash folder. Check its path and --path-map.")
            folders.add(folder)
    return sorted(folders)


def scan(client, paths, timeout=3600, poll=2.0):
    """Ask Stash to scan the folders and wait for the job to finish."""
    job = client.call(
        "mutation($input: ScanMetadataInput!) { metadataScan(input: $input) }", {"input": {"paths": paths}}
    )["metadataScan"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.call("query($id: ID!) { findJob(input: {id: $id}) { status error } }", {"id": job})["findJob"]
        # A finished job can drop out of the queue before it's polled
        if status is None or status["status"] == "FINISHED":
            return
        if status["status"] in ("FAILED", "CANCELLED"):
            raise StashError(f"Stash scan {status['status'].lower()}: {status.get('error') or ''}".strip())
        time.sleep(poll)
    raise StashError(f"Stash scan didn't finish within {timeout}s")


class _Metadata:
    """Resolve shared entities only after a file matches an item in Stash."""

    def __init__(self, client, apply, studio, tag_prefix, tags, organized, sites):
        self.client = client
        self.apply = apply
        self.studio = studio
        self.tag_prefix = tag_prefix
        self.tags = tags
        self.organized = organized
        # A studio shared by both sites has no single site URL.
        self.mixed = studio is not None and len(sites) > 1
        self.studios = {}
        self.tag_cache = {}
        self.performers = {}
        self.galleries = {}
        if studio is not None:
            # Check the requested name before scanning or making any changes.
            found = find_or_create(client, "studio", studio, False)
            if found is not None:
                self.studios[studio.lower()] = found

    def studio_id(self, site):
        name = self.studio or SITES[site]["studio"]
        key = name.lower()
        if key not in self.studios:
            extra = {} if self.mixed else {"urls": [SITES[site]["studio_url"]]}
            self.studios[key] = find_or_create(self.client, "studio", name, self.apply, extra)
        return self.studios[key]

    def tag_id(self, tag):
        key = tag.lower()
        if key not in self.tag_cache:
            self.tag_cache[key] = find_or_create(self.client, "tag", tag, self.apply)
        return self.tag_cache[key]

    def performer_id(self, site, name, *, add_url=True):
        # per site: a name on both sites is a performer with each site's
        # link and label
        key = (site, name.lower())
        if key not in self.performers:
            extra = {"urls": [SITES[site]["creator_url"].format(name)]} if add_url else {}
            self.performers[key] = find_or_create(
                self.client, "performer", name, self.apply, extra, SITES[site]["label"]
            )
        return self.performers[key]

    def tag_ids(self, meta, sources, prefix, preview=False):
        if not self.tags:
            return []
        names = [f"{prefix}{source}" for source in sorted(sources)]
        if preview:
            names.append(f"{prefix}Preview")
        return [self.tag_id(name) for name in names + meta.get("hashtags", [])]

    def update(self, kind, item, changes, counts):
        """Count the same planned changes in preview and apply mode."""
        prefix = "galleries_" if kind == "gallery" else ""
        if not changes:
            counts[prefix + "up_to_date"] += 1
            return
        counts[prefix + ("updated" if self.apply else "to_update")] += 1
        if self.apply:
            self.client.call(UPDATE[kind], {"input": {"id": item["id"], **changes}})

    def gallery_id(self, site, prefix, creator_id, meta, counts):
        """Find, fill in or create the gallery for one post or message."""
        key = (site, meta["code"])
        if key in self.galleries:
            return self.galleries[key]
        people = [creator_id] + [self.performer_id(site, name) for name in meta["mentions"]]
        tag_ids = self.tag_ids(meta, meta["sources"], prefix)
        urls = [url for url in (meta.get("url"), meta.get("replaces")) if url]
        existing = find_gallery(self.client, meta["code"], urls)
        changes = plan(existing or {}, meta, people, self.studio_id(site), tag_ids, self.organized)
        if existing:
            self.update("gallery", existing, changes, counts)
            gallery_id = existing["id"]
        elif self.apply:
            counts["galleries_created"] += 1
            gallery_id = self.client.call(CREATE_GALLERY, {"input": changes})["galleryCreate"]["id"]
        else:
            counts["galleries_to_create"] += 1
            gallery_id = None
        self.galleries[key] = gallery_id
        return gallery_id

    def plan_file(self, site, creator_id, item, entry, counts):
        prefix = SITES[site]["tag_prefix"] if self.tag_prefix is None else self.tag_prefix
        meta = entry["meta"]
        people = [creator_id] + [self.performer_id(site, name) for name in meta.get("mentions", [])]
        tag_ids = self.tag_ids(meta, entry["api_types"], prefix, site == FANSLY and entry["preview"])
        gallery_ids = [
            self.gallery_id(site, prefix, creator_id, gallery, counts)
            for gallery in entry.get("galleries", {}).values()
        ]
        return plan(item, meta, people, self.studio_id(site), tag_ids, self.organized, gallery_ids)

    def sync_creator(self, rows, site, username, files, sample):
        name = username or rows.creator
        counts = defaultdict(int)
        not_found = []
        creator_id = None
        matched = False
        for entry, stash_path in files:
            kind = KINDS.get(entry["media_type"])
            if kind is None:
                counts["unsupported_type"] += 1
                continue
            item = find_item(self.client, kind, stash_path)
            if item is None:
                counts["not_in_stash"] += 1
                if len(not_found) < sample:
                    not_found.append(stash_path)
                continue
            if not matched:
                creator_id = self.performer_id(site, name, add_url=bool(username))
                matched = True
            changes = self.plan_file(site, creator_id, item, entry, counts)
            self.update(kind, item, changes, counts)
        if not matched:
            creator_id = find_or_create(self.client, "performer", name, False)
        model = {
            "database": rows.name,
            "performer": name,
            "performer_exists": creator_id is not None,
            "files": len(files),
            **counts,
        }
        if not_found:
            model["not_in_stash_sample"] = not_found
        if counts.get("not_in_stash") and not matched:
            model["hint"] = (
                "None of these files are in Stash. Scan the folders in Stash (or use --scan), "
                "and if Stash sees them under another path, e.g. in Docker, add --path-map LOCAL=STASH."
            )
        return model, counts


def sync(
    databases,
    client,
    apply=False,
    studio=None,
    tag_prefix=None,
    tags=True,
    organized=False,
    mappings=(),
    do_scan=False,
    sample=10,
    read=None,
):
    """Sync every database; studio and tag_prefix, when given, apply to every site.

    read is what read_creators gave for rows that were read already
    (PostgreSQL's, so that its connection is closed before Stash is asked
    anything); the databases are then not looked at.
    """
    models, skipped = read_creators(creator_rows.files(databases)) if read is None else read
    models = _mapped_models(models, mappings)
    sites = {site for _, site, _, _ in models}
    metadata = _Metadata(client, apply, studio, tag_prefix, tags, organized, sites)
    if do_scan and apply:
        folders = _scan_folders(models)
        if folders:
            scan(client, folders)

    report = {"apply": apply, "models": [], "totals": defaultdict(int)}
    for rows, site, username, files in models:
        model, counts = metadata.sync_creator(rows, site, username, files, sample)
        report["models"].append(model)
        for key, value in counts.items():
            report["totals"][key] += value
        report["totals"]["files"] += len(files)
    report["models"].extend(skipped)
    if skipped:
        report["totals"]["skipped_databases"] = len(skipped)
    report["totals"] = dict(report["totals"])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog=os.path.basename(sys.argv[0]), description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="user_data.db files, or folders to search for them (e.g. <profile>/.data)")
    parser.add_argument("--postgres", action="store_true", help=f"read the PostgreSQL database ${postgres.URL_KEY} names instead of user_data.db files; give no paths with it")
    parser.add_argument("--site", choices=list(SITES), help="with --postgres, only this site's creators (default: both sites)")
    parser.add_argument("--creator", action="append", default=[], metavar="NAME", help="with --postgres, only the creators with this id (on either site) or with this username now or before, in any case; it can match more than one (default: every creator); repeatable")
    parser.add_argument("--apply", action="store_true", help="write to Stash; without it, only report")
    parser.add_argument("--url", default=os.environ.get("STASH_URL", DEFAULT_URL), help=f"Stash GraphQL URL (default {DEFAULT_URL}, or $STASH_URL)")
    parser.add_argument("--api-key", default=os.environ.get("STASH_API_KEY"), help="Stash API key, if Stash has a password (default $STASH_API_KEY)")
    parser.add_argument("--studio", help="studio to set for every site (default OnlyFans, or Fansly for Fansly databases)")
    parser.add_argument("--tag-prefix", help="prefix for the source tags for every site, e.g. 'OnlyFans Paid' (default 'OnlyFans ', or 'Fansly ' for Fansly databases)")
    parser.add_argument("--no-tags", action="store_true", help="don't add tags (source tags, and for Fansly the preview tag and hashtags)")
    parser.add_argument("--organized", action="store_true", help="also mark items as organized")
    parser.add_argument("--path-map", action="append", default=[], metavar="LOCAL=STASH", help="rewrite a path prefix when Stash sees the files elsewhere (e.g. in Docker); repeatable")
    parser.add_argument("--scan", action="store_true", help="with --apply, have Stash scan the download folders first and wait for it")
    args = parser.parse_args(argv)

    mappings = []
    for item in args.path_map:
        if "=" not in item:
            parser.error(f"--path-map needs LOCAL=STASH, got {item!r}")
        mappings.append(tuple(item.split("=", 1)))

    # Only this command's own environment says where PostgreSQL is: the
    # scraper's settings and env files aren't read
    database_url = os.environ.get(postgres.URL_KEY, "").strip()
    if args.postgres:
        if args.paths:
            parser.error("give user_data.db files or --postgres, not both")
        if not all(name.strip() for name in args.creator):
            parser.error("--creator needs a username or an id, and was given none")
        if not database_url:
            parser.error(
                f"--postgres needs {postgres.URL_KEY} set in the environment this is run in"
                " (an env file of the scraper's isn't read); see POSTGRESQL.md"
            )
    elif args.site or args.creator:
        parser.error("--site and --creator go with --postgres; with files, give that site's folder or that creator's user_data.db")
    elif not args.paths:
        parser.error("the following arguments are required: paths, or --postgres")
    elif database_url:
        print(f"warning: {FILES_NOTICE}", file=sys.stderr)

    try:
        read = None
        if args.postgres:
            sites = [args.site] if args.site else list(SITES)
            with creator_rows.in_postgres(database_url, sites, args.creator) as creators:
                read = read_creators(creators)
        report = sync(
            args.paths,
            StashClient(args.url, args.api_key),
            apply=args.apply,
            studio=args.studio,
            tag_prefix=args.tag_prefix,
            tags=not args.no_tags,
            organized=args.organized,
            mappings=mappings,
            do_scan=args.scan,
            read=read,
        )
    except (StashError, FileNotFoundError, creator_rows.NotFound, postgres.PostgresUnavailable) as e:
        # the address holds a password: a message never repeats it
        print(f"error: {postgres.masked(e, database_url) if args.postgres else e}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
