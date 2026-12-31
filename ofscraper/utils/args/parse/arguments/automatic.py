import re

import cloup as click

from ofscraper.utils.args.callbacks.parse.string import (
    StringSplitParse,
)
from ofscraper.utils.args.callbacks.parse.username import UsernameParse
from ofscraper.utils.args.types.choice import MutuallyExclusiveMultichoice


def _parse_profiles(ctx, param, value):
    out = []
    seen = set()
    for raw in value or ():
        for part in re.split(r"[,\s]+", str(raw)):
            name = part.strip()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
    return out

daemon_option = click.option(
    "-d",
    "--daemon",
    help="Run script in the background. Set value for how many minutes between script runs",
    type=float,
)

daemon_jitter_option = click.option(
    "--daemon-jitter",
    help="Add a random delay up to this many minutes to each --daemon interval (default 0)",
    type=click.FloatRange(min=0),
    default=0.0,
)

profiles_option = click.option(
    "--profiles",
    help="Comma- or space-separated profiles to run one after another on each --daemon pass (each in its own child process; cannot be combined with --live-watch or --profile)",
    multiple=True,
    default=[],
    callback=_parse_profiles,
)

action_option = click.option(
    "-a",
    "--action",
    "--actions",
    "actions",
    help="""
    Select batch action(s) to perform [like,unlike,download].
    Accepts space or comma-separated list. Like and unlike cannot be combined.
    """,
    multiple=True,
    type=MutuallyExclusiveMultichoice(
        ["unlike", "like", "download"],
        exclusion=["like", "unlike"],
        case_sensitive=False,
    ),
    default=[],
    callback=StringSplitParse,
)

dry_run_option = click.option(
    "--dry-run",
    "dry_run",
    help="Scan as usual and report how many files a download would attempt, without downloading or changing anything; needs --action download",
    is_flag=True,
    default=False,
)

dry_run_json_option = click.option(
    "--dry-run-json",
    "dry_run_json",
    help="Also write the dry run's report to this file as JSON; implies --dry-run",
    type=click.Path(dir_okay=False, writable=True),
    default=None,
)

# Livestream recording (Fansly and OnlyFans).
live_option = click.option(
    "--live",
    help="Record the selected creators (all followed creators without -u) who are live now, then continue. OnlyFans recordings are saved as MP4 (needs ffmpeg), or kept as recorded when their VP8 video would have to be encoded again for MP4",
    is_flag=True,
    default=False,
)

live_watch_option = click.option(
    "--live-watch",
    help="Keep checking who is live and record them; with --daemon it runs beside the scheduled scrapes. With -u or user filters, the creators to watch are chosen once, when watching starts",
    is_flag=True,
    default=False,
)

live_interval_option = click.option(
    "--live-interval",
    help="Seconds between live checks in --live-watch (default 60, plus random jitter up to --live-jitter)",
    type=click.IntRange(min=10),
    default=None,
)

live_jitter_option = click.option(
    "--live-jitter",
    help="Max random extra seconds added to each --live-watch check interval (default 10)",
    type=click.FloatRange(min=0),
    default=None,
)

live_max_option = click.option(
    "--live-max",
    help="Most livestreams recorded at the same time (default 2)",
    type=click.IntRange(min=1),
    default=None,
)

live_chat_option = click.option(
    "--live-chat",
    help="Also save livestream chat (read-only; off by default). OnlyFans: comments and the tips' running total as subtitles beside the recording, deleted after 7 days; tip amounts, the tip goal and viewer counts go in the database. Fansly: a .jsonl file",
    is_flag=True,
    default=False,
)

live_view_option = click.option(
    "--live-view",
    help="Open each livestream in VLC while it's recorded (off by default; VLC has to be installed). With --live-chat the newest comments are shown over the picture, which is then about 12 seconds behind so that they match it",
    is_flag=True,
    default=False,
)

mark_read_option = click.option(
    "--mark-read",
    help="OnlyFans only, with --live-watch: mark these creators' chats as read as their messages arrive, paid messages and tips included. Comma- or space-separated usernames; other chats aren't touched",
    default=None,
    multiple=True,
    callback=UsernameParse,
)

download_new_option = click.option(
    "--download-new",
    help="With --live-watch / ofscraper watch: download these creators' new posts and messages as they arrive (OnlyFans real-time socket; Fansly periodic scan). Comma- or space-separated usernames, or 'all' for all active creators",
    default=None,
    multiple=True,
    callback=UsernameParse,
)


def _parse_watch_areas(ctx, param, value):
    if not value:
        return None
    valid = {"posts", "messages", "live"}
    out = []
    for raw in value:
        for part in str(raw).replace(",", " ").split():
            item = part.strip().lower()
            if not item:
                continue
            if item == "timeline":
                item = "posts"
            elif item == "livestreams":
                item = "live"
            if item not in valid:
                raise click.BadParameter(
                    f"Unknown watch area '{part}'. Choose from: posts, messages, live.",
                    ctx=ctx,
                    param=param,
                )
            if item not in out:
                out.append(item)
    return tuple(out) if out else None


watch_areas_option = click.option(
    "--watch-areas",
    help="With --live-watch / ofscraper watch: which areas to watch (posts, messages, live). Only what's posted or sent from when it starts (with a 5-minute clock-skew margin) is downloaded, and posts that open up. Omit to watch livestreams plus any configured download-new areas",
    default=None,
    multiple=True,
    callback=_parse_watch_areas,
)

watch_interval_option = click.option(
    "--watch-interval",
    help="With --live-watch / ofscraper watch on Fansly: minutes between periodic new-post/message scans (default 30)",
    type=click.IntRange(min=1),
    default=None,
)

refresh_users_option = click.option(
    "--refresh-users",
    "--live-pull",
    "--daemon-pull",
    "refresh_users",
    help="Force a refresh of the model list on each pass in daemon, live, and prompt modes across OnlyFans and Fansly",
    is_flag=True,
    default=False,
)
