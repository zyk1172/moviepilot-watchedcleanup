"""MoviePilot V3 已看剧集清理。"""

from copy import deepcopy

from app.schemas.types import MessageType
from app.sdk import scheduler
from app.sdk.config import settings
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper
from apscheduler.triggers.cron import CronTrigger

from . import views
from .engine import Cleanup, Journal, reason, remeasure, threshold
from .moviepilot import MoviePilot
from .storage import disk_rows, volumes


class WatchedCleanup(_PluginBase):
    """仅在选定媒体库卷超线后推进订阅、移除连续已看分集。"""

    plugin_name = "已看剧集清理"
    plugin_desc = "按磁盘使用率和 Plex 已看状态推进订阅起始集，清理媒体库中的连续已看剧集。"
    plugin_icon = "watchedcleanup.png"
    plugin_version = "1.0.0"
    plugin_author = "zyk1172"
    author_url = "https://github.com/zyk1172"
    plugin_config_prefix = "watchedcleanup_"
    plugin_order = 50
    auth_level = 1
    _config = views.DEFAULTS
    _stopped = True
    _problem = ""

    def init_plugin(self, config=None):
        self._config = {**deepcopy(views.DEFAULTS), **deepcopy(config or {})}
        self._stopped = False
        self._problem = ""
        self._trigger = None
        try:
            self._trigger = CronTrigger.from_crontab(self._config["cron"], timezone=settings.TZ)
        except TypeError, ValueError, AttributeError:
            self._problem = "Cron 无效，定时任务已停用"
        if self._config.get("once") is True:
            self._config["once"] = False
            self.update_config(self._config)
            if not self._schedule("preview", self.preview_once, "已看剧集清理 · 预演", 3):
                self._problem = "预演任务未能注册，请在调度服务就绪后重试"

    def _schedule(self, job, func, name, delay, **kwargs):
        try:
            return scheduler.add_plugin_once_job(
                self.__class__.__name__, job, func, name, delay_seconds=delay, func_kwargs=kwargs
            )
        except Exception as exc:
            logger.warning(f"已看剧集清理调度失败 {reason(exc)}")
            return False

    def get_state(self):
        return not self._stopped and self._config.get("enabled") is True

    @staticmethod
    def get_command():
        return []

    def get_api(self):
        return []

    def get_service(self):
        if not self.get_state() or not self._trigger:
            return []
        return [
            {
                "id": "WatchedCleanup.Check",
                "name": "已看剧集清理 · 检查存储",
                "trigger": self._trigger,
                "func": self.check,
                "kwargs": {},
            }
        ]

    def stop_service(self):
        self._stopped = True
        self._config = deepcopy(views.DEFAULTS)

    def check(self):
        if self.get_state():
            return self._run(False)

    def preview_once(self):
        if not self._stopped:
            return self._run(True)

    def _run(self, manual):
        config = self._config
        try:
            cleanup = Cleanup(
                MoviePilot(self.systemconfig),
                Journal(self.get_data_path()),
                config,
                lambda: not self._stopped and self._config is config,
            )
            report = cleanup.run(manual)
        except Exception as exc:
            logger.error(f"已看剧集清理未能完成 {reason(exc)}")
            return None
        errors = report["errors"] + [row["error"] for row in report["rows"] if row["error"]]
        logger.info(f"已看剧集清理 {views.summary(report)} · {len(errors)} 项异常")
        if not report["preview"] and (report["removed"] or errors):
            if report["removed"]:
                self._schedule(
                    "space-" + report["id"],
                    self.recheck,
                    "已看剧集清理 · 空间复测",
                    120,
                    report_id=report["id"],
                )
            if config.get("notify") is True:
                lines = [views.summary(report), *views.delta_text(report)]
                lines += [
                    f"{r['name']} 起始集 {r['old']} → {r['new']}" for r in report["rows"] if r.get("committed")
                ]
                lines += errors[:5]
                try:
                    self.post_message(
                        mtype=MessageType.Plugin,
                        title="已看剧集清理" + (" · 有异常" if errors else " · 完成"),
                        text="\n".join(lines),
                    )
                except Exception as exc:
                    logger.warning(f"清理结果通知发送失败 {reason(exc)}")
        return report

    def recheck(self, report_id):
        """外部插件可能稍后释放原件，只复测，不发起第二次清理。"""
        if not self.get_state():
            return
        try:
            log = Journal(self.get_data_path())
            with log.exclusive():
                history = log.read("history", [])
                for report in history:
                    if report["id"] == report_id:
                        remeasure(report["disks"], "later")
                        log.write("history", history)
                        break
        except Exception as exc:
            logger.warning(f"已看剧集清理空间复测失败 {reason(exc)}")

    def get_form(self):
        errors, servers, roots, subs = [], [], [], []
        try:
            host = MoviePilot(self.systemconfig)
            roots, _ = host.choices()
            subs = host.subscriptions()
            servers = list(MediaServerHelper().get_services(type_filter="plex"))
        except Exception as exc:
            errors.append(reason(exc))
        return views.form(servers, roots, subs, errors)

    def _data(self):
        errors = [self._problem] if self._problem else []
        disks, history, subs = [], [], []
        try:
            history = Journal(self.get_data_path()).read("history", [])
            host = MoviePilot(self.systemconfig)
            subs = host.subscriptions()
            roots, _ = host.directories(self._config)
            mounts, failed = volumes(roots)
            disks = disk_rows(mounts, threshold(self._config["threshold"]))
            errors.extend("目录或挂载不可用 " + name for name in failed)
        except Exception as exc:
            errors.append(reason(exc))
        return disks, subs, history, errors

    def get_page(self):
        return views.page(self._config, *self._data())

    def get_dashboard_meta(self):
        return [{"key": "storage", "name": "已看剧集 · 存储空间"}]

    def get_dashboard(self, key="storage", **kwargs):
        disks, _, history, _ = self._data()
        return (
            {"cols": 12, "md": 6},
            {"title": "已看剧集 · 存储空间", "refresh": 120},
            views.dashboard(disks, history),
        )
