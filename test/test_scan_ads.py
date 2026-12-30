"""Tests for the offline ``scan-ads`` library scanner tool."""

from __future__ import annotations

import json

import ofscraper.__main__  # noqa: F401
import ofscraper.commands.scan_ads as scan_ads
import ofscraper.tui.tools_model as tools_model


def test_scan_ads_preview_and_quarantine(monkeypatch, tmp_path, capsys):
    creator_dir = tmp_path / "alice" / "Images"
    creator_dir.mkdir(parents=True)
    ad_img = creator_dir / "promo.jpg"
    blur_img = creator_dir / "teaser.jpg"
    clean_img = creator_dir / "good.jpg"
    for p in (ad_img, blur_img, clean_img):
        p.write_bytes(b"fake-image-bytes")

    monkeypatch.setattr(
        scan_ads.sticker_ads,
        "is_sticker_ad",
        lambda path, creator_username=None: path.name == "promo.jpg",
    )
    monkeypatch.setattr(
        scan_ads.sticker_ads,
        "is_blurred_preview",
        lambda path: path.name == "teaser.jpg",
    )

    # Dry-run JSON preview leaves all files untouched
    assert scan_ads.main([str(tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["scanned"] == 3
    assert payload["flagged"] == 2
    assert payload["action"] == "preview"
    assert {h["reason"] for h in payload["hits"]} == {"sticker", "blurred"}
    assert ad_img.exists() and blur_img.exists() and clean_img.exists()

    # --apply moves flagged files to _quarantined_ads/ and leaves clean_img in place
    assert scan_ads.main([str(tmp_path), "--apply"]) == 0
    capsys.readouterr()
    assert not ad_img.exists()
    assert not blur_img.exists()
    assert clean_img.exists()
    assert (tmp_path / "_quarantined_ads" / "alice" / "Images" / "promo.jpg").is_file()
    assert (tmp_path / "_quarantined_ads" / "alice" / "Images" / "teaser.jpg").is_file()


def test_tools_model_runs_scan_ads_preview(monkeypatch, tmp_path):
    img = tmp_path / "pic.jpg"
    img.write_bytes(b"data")
    monkeypatch.setattr(scan_ads.sticker_ads, "is_sticker_ad", lambda *_a, **_k: False)
    monkeypatch.setattr(scan_ads.sticker_ads, "is_blurred_preview", lambda *_a, **_k: False)

    res = tools_model.run_maintenance_tool("scan_ads", target_path=str(tmp_path), apply=False)
    assert res.ok is True
    assert res.tool == "scan_ads"


def test_scan_ads_apply_syncs_user_data_db(monkeypatch, tmp_path):
    import contextlib
    import sqlite3

    creator_dir = tmp_path / "alice" / "Images"
    creator_dir.mkdir(parents=True)
    ad_img = creator_dir / "promo.jpg"
    ad_img.write_bytes(b"ad-bytes")

    db_path = tmp_path / "alice" / "user_data.db"
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn, conn:
        conn.execute(
            "CREATE TABLE medias (media_id INTEGER, directory TEXT, filename TEXT, "
            "size INTEGER, downloaded INTEGER, skip_permanent INTEGER)"
        )
        conn.execute(
            "INSERT INTO medias VALUES (1, ?, ?, 8, 1, NULL)",
            (str(creator_dir), "promo.jpg"),
        )

    monkeypatch.setattr(scan_ads.sticker_ads, "is_sticker_ad", lambda *_a, **_k: True)
    monkeypatch.setattr(scan_ads.sticker_ads, "is_blurred_preview", lambda *_a, **_k: False)

    assert scan_ads.main([str(tmp_path), "--apply"]) == 0
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        row = conn.execute(
            "SELECT directory, filename, size, downloaded, skip_permanent FROM medias WHERE media_id = 1"
        ).fetchone()
    assert row == (None, None, None, 1, 1)
