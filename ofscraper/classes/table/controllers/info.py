"""Text of the check table's info bars, as Rich markup."""

from ofscraper.classes.table.utils.names import column_label


def _sort_label(key, reverse) -> tuple[str, str]:
    return column_label(key or "number"), "Desc" if reverse else "Asc"


def media_info(table_data, filtered, page, per_page, sortkey, reverse) -> tuple[str, str]:
    """(database bar, view bar) for the media table."""
    sort_name, sort_dir = _sort_label(sortkey, reverse)

    total_items = len(table_data)
    unlocked_items = sum(1 for row in table_data if row.get("unlocked") is True)
    db_dl = sum(1 for row in table_data if row.get("downloaded") is True)
    undownloaded = [
        row for row in table_data if row.get("unlocked") is True and not row.get("downloaded")
    ]
    db_miss = len(undownloaded)
    unique_to_download = len(set(row.get("media_id") for row in undownloaded if "media_id" in row))

    filtered_items = len(filtered)
    unique_items = len(set(row.get("media_id") for row in filtered if "media_id" in row))

    def count(mediatype):
        return sum(1 for r in filtered if str(r.get("mediatype")).lower() == mediatype)

    db_line_1 = f"[bold ansi_blue]Database:[/bold ansi_blue] {total_items} total | {unlocked_items} unlocked"
    db_line_2 = f"[bold ansi_blue]Status:[/bold ansi_blue] {db_dl} dl'd | {db_miss} missing ({unique_to_download} unique)"

    view_str = f"[bold ansi_blue]Sort:[/bold ansi_blue] {sort_name} ({sort_dir})"
    filt_str = f"[bold ansi_blue]Showing:[/bold ansi_blue] {filtered_items} / {total_items} ({unique_items} unique)"
    type_str = f"[bold ansi_blue]Media:[/bold ansi_blue] {count('videos')} vids | {count('images')} pics | {count('audios')} aud"
    view = f"{view_str}\n{filt_str}\n{type_str}"
    if total_items == 0:
        view += "\n[bold ansi_red]No items loaded[/bold ansi_red]"
    elif filtered_items == 0:
        view += "\n[bold ansi_red]All items filtered out[/bold ansi_red]"
    return f"{db_line_1}\n{db_line_2}", view


def post_info(post_data, filtered, page, per_page, sortkey, reverse) -> tuple[str, str]:
    """(posts bar, view bar) for the post table."""
    sort_name, sort_dir = _sort_label(sortkey, reverse)
    total_posts = len(post_data)
    unlocked_posts = sum(1 for r in post_data if r.get("unlocked"))
    locked_posts = total_posts - unlocked_posts
    filtered_posts = len(filtered)
    new_media_total = sum(int(r.get("new_media", 0)) for r in filtered)
    posts = (
        f"[bold ansi_blue]Posts:[/bold ansi_blue] {total_posts} total | {unlocked_posts} unlocked | {locked_posts} locked\n"
        f"[bold ansi_blue]Net New:[/bold ansi_blue] {new_media_total} media"
    )
    view_str = f"[bold ansi_blue]Sort:[/bold ansi_blue] {sort_name} ({sort_dir})"
    filt_str = f"[bold ansi_blue]Showing:[/bold ansi_blue] {filtered_posts} / {total_posts}"
    view = f"{view_str}\n{filt_str}"
    if total_posts == 0:
        view += "\n[bold ansi_red]No posts loaded[/bold ansi_red]"
    elif filtered_posts == 0:
        view += "\n[bold ansi_red]All posts filtered out[/bold ansi_red]"
    return posts, view


def cart_info(queued: int, downloading: int) -> str:
    return f"[bold ansi_blue]Cart:[/bold ansi_blue] {queued} queued | {downloading} active"
