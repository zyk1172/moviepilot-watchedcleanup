"""用 MoviePilot 3.3.3 原生加载器、数据库和订阅事务测试插件。"""

import json
import logging
from pathlib import Path

from app.runtime.compat.diagnostics import scan_plugin_legacy_imports
from app.runtime.extensions.plugin.loader import PluginLoader
from app.sdk.plugin import _PluginBase
from app.startup.initializers.plugins import _prepare_legacy_plugin_import

ROOT = Path(__file__).resolve().parents[1]


def test_loader(ui_nodes):
    loader = PluginLoader(
        plugins_root=ROOT / "plugins.v3",
        import_preparer=_prepare_legacy_plugin_import,
        import_scanner=scan_plugin_legacy_imports,
        log=logging.getLogger(__name__),
    )
    (cls,) = loader.load("WatchedCleanup", [], lambda obj: issubclass(obj, _PluginBase) and obj != _PluginBase)
    plugin = cls()
    meta = json.loads((ROOT / "package.v3.json").read_text())["WatchedCleanup"]
    assert cls.plugin_version == meta["version"]
    assert (ROOT / "icons" / meta["icon"]).is_file()
    assert cls.plugin_name == meta["name"] and cls.plugin_desc == meta["description"]
    plugin.init_plugin()
    form, defaults = plugin.get_form()
    assert defaults["dry_run"] and not plugin.get_state()
    settings = list(ui_nodes(form))
    status = next(item for item in settings if item["props"].get("model") == "enabled")
    assert status["component"] == "VBtnToggle"
    assert [(button["text"], button["props"]["value"]) for button in status["content"]] == [
        ("停用插件", False),
        ("启用插件", True),
    ]
    tabs, window = [item for item in settings if item["props"].get("model") == "trigger_mode"]
    assert (tabs["component"], window["component"]) == ("VTabs", "VWindow")
    for tab, panel, mode, field in zip(
        tabs["content"],
        window["content"],
        ("storage", "episodes"),
        ("threshold", "episode_threshold"),
        strict=True,
    ):
        assert tab["props"]["value"] == panel["props"]["value"] == mode
        assert tab["props"]["aria-controls"] == panel["props"]["id"]
        assert panel["props"]["aria-labelledby"] == tab["props"]["id"]
        assert panel["content"][0]["props"]["model"] == field
    assert any(item["text"] == "暂无可管理的在订剧季。" for item in settings)
    assert plugin.get_service() == []
    assert {route["path"] for route in plugin.get_api()} == {"/run-once", "/run-status"}
    plugin.init_plugin({"enabled": True})
    (service,) = plugin.get_service()
    assert service["func"] == plugin.check
    assert plugin.get_page() and plugin.get_dashboard("storage")[2]
    assert plugin.preview_once()["errors"]
    plugin.stop_service()
    assert not plugin.get_service()


def test_v3_market_candidate(monkeypatch):
    from app.adapters.external.plugin.client import PluginMarketTransport

    market = PluginMarketTransport()
    monkeypatch.setattr(market, "get_local_repo_paths", lambda: [ROOT])
    candidate = market.get_local_plugin_candidates()["WatchedCleanup"]
    assert candidate["package_version"] == "v3"
    assert candidate["system_version_compatible"]
    assert candidate["path"] == ROOT / "plugins.v3" / "watchedcleanup"
