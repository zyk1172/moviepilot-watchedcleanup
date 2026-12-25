"""Run explicitly from a pinned MoviePilot checkout using its own pytest plugin."""

from importlib.util import find_spec
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.testing import bootstrap

ROOT = Path(__file__).resolve().parents[1]
V3 = find_spec("app.sdk") is not None
MEDIA_IDS = count(4521)

if V3:
    bootstrap.prepare_v3_backend(ROOT)
else:
    bootstrap.prepare_v2_backend(ROOT)

    # V2's testing bootstrap exposes top-level plugin packages. Its production loader uses this namespace.
    from app import plugins

    plugins.__path__.insert(0, str(ROOT / "plugins.v2"))


@pytest.fixture
def installation(tmp_path, monkeypatch):
    import json
    import os

    from app.db.models.subscribe import Subscribe
    from app.db.models.transferhistory import TransferHistory
    from app.plugins.watchedcleanup import WatchedCleanup
    from app.plugins.watchedcleanup.evidence import selection
    from app.plugins.watchedcleanup.legacy import get_session_factory
    from app.plugins.watchedcleanup.moviepilot import MoviePilot
    from app.plugins.watchedcleanup.storage import Blocked

    folder, downloads = tmp_path / "library", tmp_path / "downloads"
    folder.mkdir()
    downloads.mkdir()
    target = folder / "S01E02.mkv"
    source = downloads / target.name
    source.write_bytes(b"video")
    os.link(source, target)

    media_id = next(MEDIA_IDS)
    identity = {"media_source": "themoviedb", "media_id": str(media_id)}
    if not hasattr(Subscribe, "media_source"):
        identity = {"tmdbid": media_id}
    with get_session_factory().begin() as db:
        sub = Subscribe(
            name="测试剧集",
            type="电视剧",
            state="R",
            username="admin",
            season=1,
            start_episode=1,
            total_episode=3,
            date="2026-01-02 00:00:00",
            **identity,
        )
        db.add(sub)
        db.flush()
        key = sub.id
        db.add(
            TransferHistory(
                **identity,
                src=str(source),
                dest=str(target),
                src_storage="local",
                dest_storage="local",
                seasons="S01",
                episodes="E02",
                type="电视剧",
                status=True,
                downloader="test",
                download_hash="abc",
            )
        )

    plugin = WatchedCleanup()
    index = ROOT / ("package.v3.json" if V3 else "package.v2.json")
    assert plugin.plugin_version == json.loads(index.read_text())["WatchedCleanup"]["version"]
    plugin.systemconfig = SimpleNamespace(
        get=lambda _: [
            {
                "library_storage": "local",
                "library_path": str(folder),
                "download_path": str(downloads),
                "storage": "local",
            }
        ]
    )
    host = MoviePilot(plugin.systemconfig)
    sub = host.get(key)
    assert sub.media_id == str(media_id)
    assert selection(sub) in {selection(candidate) for candidate in host.subscriptions()}
    assert len(list(host.records(sub))) == 1
    monkeypatch.setattr(
        type(host.chain),
        "list_torrents",
        lambda *a, **kw: [SimpleNamespace(downloader="test", hash="abc", save_path=str(downloads))],
    )
    monkeypatch.setattr(type(host.chain), "torrent_files", lambda *a, **kw: [SimpleNamespace(name=source.name)])
    monkeypatch.setattr(MoviePilot, "refresh", Mock())
    shown = {
        "id": 12,
        "parent": 1,
        "season": 1,
        "episode": 2,
        "watched": True,
        "playing": False,
        "path": str(target),
        "section": 3,
    }
    plex = SimpleNamespace(
        season=lambda _: ({2: [shown]}, {str(target): {(1, 2)}}),
        identity="fixture",
        rules=[],
        verify_watch=Mock(),
        refresh=Mock(),
    )
    monkeypatch.setattr(MoviePilot, "plex", staticmethod(lambda _: plex))
    monkeypatch.setattr(plugin, "get_data_path", lambda: tmp_path)
    monkeypatch.setattr(plugin, "post_message", Mock())
    plugin.init_plugin(
        {
            "enabled": True,
            "dry_run": False,
            "roots": [str(folder)],
            "subscriptions": [selection(sub)],
            "threshold": 1,
            "notify": False,
        }
    )
    config = plugin._config.copy()
    config.update(trigger_mode="episodes", episode_threshold=1)
    # The production threshold is strictly positive. Seed another recognized episode to exceed it.
    spare = folder / "S01E03.mkv"
    spare.write_bytes(b"unwatched")
    with get_session_factory().begin() as db:
        db.add(
            TransferHistory(
                **identity,
                src=str(tmp_path / "incoming.mkv"),
                dest=str(spare),
                src_storage="local",
                dest_storage="local",
                seasons="S01",
                episodes="E03",
                type="电视剧",
                status=True,
            )
        )
    plugin.init_plugin(config)
    yield plugin, host, sub, target, source, spare, Blocked
    plugin.stop_service()


def test_install_preview_and_execute_preserve_original(installation):
    plugin, host, sub, target, source, spare, blocked = installation
    assert plugin.get_form() and plugin.get_page() and plugin.get_dashboard()[2]
    assert {route["path"] for route in plugin.get_api()} == {"/run-once", "/run-status"}
    preview = plugin.preview_once()
    assert preview["planned"] == 1 and preview["rows"][0]["new"] == 3, preview
    assert target.is_file() and host.get(sub.id).start_episode == 1
    result = plugin.check()
    assert result["removed"] == 1 and not result["errors"], result
    assert host.get(sub.id).start_episode == 3
    assert source.is_file() and spare.is_file() and not target.exists()
    with pytest.raises(blocked):
        host.advance(sub, 4)


def test_manages_completed_subscription_from_host_history(installation):
    from app.db.models.subscribe import Subscribe
    from app.db.models.subscribehistory import SubscribeHistory
    from app.plugins.watchedcleanup.evidence import completed, selection
    from app.plugins.watchedcleanup.legacy import get_session_factory

    plugin, host, sub, target, source, spare, _ = installation
    with get_session_factory().begin() as db:
        row = db.get(Subscribe, sub.id)
        payload = {
            column.key: getattr(row, column.key)
            for column in SubscribeHistory.__table__.columns
            if column.key != "id" and hasattr(row, column.key)
        }
        history = SubscribeHistory(**(payload | {"date": "2026-02-01 00:00:00"}))
        db.add(history)
        db.delete(row)
        db.flush()
        hid = history.id
    archive = next(
        candidate for candidate in host.managed_subscriptions() if completed(candidate) and candidate.id == hid
    )
    assert selection(archive) != selection(sub)
    assert "已完成" in str(plugin.get_form())
    assert plugin.check()["removed"] == 0 and target.exists()
    plugin.init_plugin(dict(plugin._config, subscriptions=[selection(archive)]))
    checked = plugin.preview_once()
    assert checked["planned"] == 1 and target.exists(), checked
    result = plugin.check()
    assert result["removed"] == 1 and not result["errors"], result
    assert result["rows"][0]["completed"] and not result["rows"][0].get("committed")
    assert not target.exists() and source.exists() and spare.exists() and host.get(sub.id) is None
    with get_session_factory()() as db:
        assert db.get(SubscribeHistory, hid).start_episode == 1


def test_manual_queue_on_hosts_without_one_shot_scheduler(installation, monkeypatch):
    from threading import Event

    from app.plugins.watchedcleanup import platform

    if getattr(platform.scheduler, "add_plugin_once_job", None):
        pytest.skip("This host supplies its own one-shot scheduler")
    plugin, *_ = installation
    completed = Event()
    calls = []

    def execute(manual, config, trigger):
        calls.append((manual, config["enabled"], trigger))
        completed.set()

    monkeypatch.setattr(plugin, "_execute", execute)
    assert plugin.queue_once()["data"]["queued"]
    assert completed.wait(2) and calls == [(True, True, "manual")]
