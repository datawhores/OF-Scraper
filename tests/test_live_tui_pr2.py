from ofscraper.classes.live_tui.formatters import format_cells, format_telemetry
from ofscraper.classes.live_tui.state import LiveStore, StreamRowState


def test_removed_creator_does_not_resurrect_on_stream_event():
    store = LiveStore()
    store.apply_targets("fansly", [{"accountId": "101", "username": "alice"}])
    entry = store.get("fansly:101")
    assert entry is not None

    store.remove_entry(entry)
    assert "fansly:101" not in store.streams

    # Subsequent stream event with account_id must not resurrect the row
    res, _, _ = store.apply_stream_event(
        "fansly", {"account_id": "101", "username": "alice", "status": "recording"}
    )
    assert res is None
    assert "fansly:101" not in store.streams

    # Placeholder-only removal must also block later stream events with account_id
    store.removed_keys.add("fansly:bob")
    res_bob, _, _ = store.apply_stream_event(
        "fansly", {"account_id": "202", "username": "bob", "status": "recording"}
    )
    assert res_bob is None
    assert "fansly:202" not in store.streams
    assert "fansly:bob" not in store.streams


def test_explicit_creator_persists_across_offline_polls_when_following_off():
    store = LiveStore()
    store.mark_explicit("fansly", ["alice"])

    # Stream event arrives before targets event
    entry, _, _ = store.apply_stream_event(
        "fansly", {"account_id": "101", "username": "alice", "status": "online"}
    )
    assert entry is not None
    assert entry.explicit is True

    # Non-explicit creator also appears
    store.apply_stream_event(
        "fansly", {"account_id": "202", "username": "bob", "status": "online"}
    )

    # Offline poll with Following OFF keeps explicit alice and drops non-explicit bob
    store.apply_poll_ok("fansly", [], include_following=False)
    assert "fansly:101" in store.streams
    assert store.streams["fansly:101"].status == "offline"
    assert "fansly:202" not in store.streams


def test_monitored_count_excludes_ended_failed_stopped_and_recording():
    store = LiveStore()
    statuses = {
        "1": "offline",
        "2": "online",
        "3": "queued",
        "4": "recording",
        "5": "stopped",
        "6": "ended",
        "7": "failed",
    }
    for aid, st in statuses.items():
        store.streams[f"fansly:{aid}"] = StreamRowState(
            key=f"fansly:{aid}",
            site="Fansly",
            account_id=aid,
            username=f"user{aid}",
            status=st,
        )

    assert store.monitored_count() == 3


def test_monitoring_badge_and_status_dot():
    row = StreamRowState(
        key="fansly:1",
        site="Fansly",
        account_id="1",
        username="alice",
        status="offline",
    )
    cells = format_cells(row, 1000.0, chat_enabled=False)
    assert "[MONITORING]" in cells["status"].plain
    assert "○" in cells["status"].plain


def test_refresh_telemetry_escapes_last_error_markup():
    err = "[Errno 104] Connection reset [/bad] extra details beyond 45 chars"
    _, mid, _ = format_telemetry(
        site_label="Fansly",
        watch=True,
        interval=60,
        chat_enabled=False,
        poll_count=1,
        recording=0,
        max_concurrent=2,
        online_cnt=0,
        queued=0,
        monitored=3,
        stopping=False,
        poll_state="error",
        paused=False,
        next_poll_deadline=None,
        last_error=err,
        total_bytes=0,
        total_speed=0.0,
        now_mono=0.0,
    )
    assert r"[Errno 104] Connection reset \[/bad]" in mid
    assert "Monitored: 3" in mid
