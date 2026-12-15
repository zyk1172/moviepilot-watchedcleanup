"""MoviePilot V3 已看剧集清理。"""

from copy import deepcopy
from threading import Lock
from typing import Annotated
from uuid import uuid4

from app.api.dependencies.auth import get_current_active_superuser
from app.schemas.types import MessageType
from app.sdk import scheduler
from app.sdk.config import settings
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper
from apscheduler.triggers.cron import CronTrigger
from fastapi import Body, Depends, HTTPException
from pydantic import StrictBool

from . import views
from .engine import (
    PROGRESS_FAILURE,
    Cleanup,
    Journal,
    cleanup_condition,
    now,
    progress_failures,
    reason,
    remeasure,
)
from .evidence import selection
from .moviepilot import MoviePilot
from .storage import disk_rows, volumes


class WatchedCleanup(_PluginBase):
    """定时检查触发条件，按同季观看进度推进订阅并移除符合条件的文件。"""

    plugin_name = "已看剧集清理"
    plugin_desc = "按存储或在库集数条件，依据 Plex 已看进度推进订阅并清理媒体库剧集。"
    plugin_icon = "watchedcleanup.png"
    plugin_version = "1.2.8"
    plugin_author = "zyk1172"
    author_url = "https://github.com/zyk1172"
    plugin_config_prefix = "watchedcleanup_"
    plugin_order = 50
    auth_level = 1
    _config = views.DEFAULTS
    _stopped = True
    _problem = ""

    def __init__(self):
        super().__init__()
        self._run_gate = Lock()
        self._running = False
        self._manual_ticket = None
        self._run_error = ""

    def init_plugin(self, config=None):
        with self._run_gate:
            self._manual_ticket = None
            self._run_error = ""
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
            if not self._schedule("preview", self.preview_once, "已看剧集清理 · 检查可清理文件", 3):
                self._problem = "检查任务未能注册，请在调度服务就绪后重试"
        if self.get_state() and self._config.get("dry_run") is False:
            try:
                history = Journal(self.get_data_path()).read("history", [])
                pending = next((report for report in history if progress_failures(report)), None)
                if pending:
                    self._schedule(
                        "progress-" + pending["id"],
                        self.recheck,
                        "已看剧集清理 · 复核订阅进度",
                        10,
                        report_id=pending["id"],
                        measure_space=False,
                    )
            except Exception as exc:
                logger.warning(f"已看剧集清理读取待复核记录失败 {reason(exc)}")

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
        admin = [Depends(get_current_active_superuser)]
        return [
            {
                "path": "/run-once",
                "endpoint": self.queue_once,
                "methods": ["POST"],
                "auth": "bear",
                "dependencies": admin,
                "summary": "手动清理或检查可清理文件",
            },
            {
                "path": "/run-status",
                "endpoint": self.run_status,
                "methods": ["GET"],
                "auth": "bear",
                "dependencies": admin,
                "summary": "查询清理任务状态",
            },
        ]

    def queue_once(self, preview: Annotated[StrictBool, Body(embed=True)] = True):
        """使用宿主调度器提交一次性任务。手动执行沿用已保存的清理条件和开关。"""
        with self._run_gate:
            if self._stopped or (not preview and not self.get_state()):
                raise HTTPException(409, "请先在设置中启用插件并保存")
            if self._running or self._manual_ticket:
                return {"success": True, "message": "已有任务在处理", "data": {"queued": False}}
            ticket = uuid4().hex
            self._manual_ticket = ticket
            self._run_error = ""
            is_preview = preview or self._config.get("dry_run") is not False

        name = "检查可清理文件" if is_preview else "手动清理"
        if not self._schedule(
            f"manual-{ticket}", self._run, f"已看剧集清理 · {name}", 0, manual=preview, ticket=ticket
        ):
            with self._run_gate:
                if self._manual_ticket == ticket:
                    self._manual_ticket = None
                    self._run_error = "调度器未能接受请求，请稍后重试。"
            raise HTTPException(503, "调度器未能接受请求，请稍后重试")
        return {"success": True, "message": "任务已提交", "data": {"queued": True}}

    def run_status(self):
        with self._run_gate:
            return {
                "success": True,
                "data": {
                    "running": self._running,
                    "queued": bool(self._manual_ticket) and not self._running,
                    "error": self._run_error,
                },
            }

    def get_service(self):
        if not self.get_state() or not self._trigger:
            return []
        return [
            {
                "id": "WatchedCleanup.Check",
                "name": "已看剧集清理 · 检查清理条件",
                "trigger": self._trigger,
                "func": self.check,
                "kwargs": {},
            }
        ]

    def stop_service(self):
        with self._run_gate:
            self._stopped = True
            self._manual_ticket = None
            self._config = deepcopy(views.DEFAULTS)

    def check(self):
        if self.get_state():
            return self._run(False)

    def preview_once(self):
        if not self._stopped:
            return self._run(True)

    def _run(self, manual, ticket=None):
        with self._run_gate:
            if self._stopped or self._running or self._manual_ticket != ticket:
                return None
            self._running = True
            self._run_error = ""
            config = self._config
        try:
            trigger = "manual" if ticket or manual else "scheduled"
            return self._execute(manual, config, trigger)
        finally:
            with self._run_gate:
                self._running = False
                if self._manual_ticket == ticket:
                    self._manual_ticket = None

    def _execute(self, manual, config, trigger):
        try:
            cleanup = Cleanup(
                MoviePilot(self.systemconfig),
                Journal(self.get_data_path()),
                config,
                lambda: not self._stopped and self._config is config,
            )
            report = cleanup.run(manual, trigger=trigger)
        except Exception as exc:
            message = reason(exc)
            with self._run_gate:
                self._run_error = message
            logger.error(f"已看剧集清理未能完成 {message}")
            return None
        errors = report["errors"] + [row["error"] for row in report["rows"] if row["error"]]
        logger.info(f"已看剧集清理 {views.summary(report)} · {len(errors)} 项异常")
        if not report["preview"] and (report["removed"] or errors):
            if report["removed"] or progress_failures(report):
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

    def recheck(self, report_id, measure_space=True):
        """空间复测和订阅缺集复核共用报告锁。"""
        if not self.get_state():
            return
        try:
            config = self._config
            log = Journal(self.get_data_path())
            with log.exclusive():
                history = log.read("history", [])
                for report in history:
                    if report["id"] == report_id:
                        if measure_space and report["removed"]:
                            remeasure(report["disks"], "later")
                        if config.get("dry_run") is False:
                            self._retry_progress(report, config)
                        log.write("history", history)
                        break
        except Exception as exc:
            logger.warning(f"已看剧集清理结果复核失败 {reason(exc)}")

    def _retry_progress(self, report, config):
        pending = progress_failures(report)
        if not pending:
            return
        host = MoviePilot(self.systemconfig)
        configured = set(config.get("subscriptions") or [])
        current = {selection(sub): sub for sub in host.subscriptions()}
        for row, previous in pending:
            if not self.get_state() or self._config is not config:
                return
            sub = current.get(row["key"])
            if not sub or row["key"] not in configured or (sub.start_episode or 1) != row["new"]:
                continue
            try:
                host.refresh(sub)
            except Exception as exc:
                failure = PROGRESS_FAILURE + reason(exc)
                row["progress_error"] = failure
                if previous in report["errors"]:
                    report["errors"].remove(previous)
                report["errors"].append(failure)
                logger.warning(f"已看剧集清理 {sub.name} {failure}")
            else:
                if previous in report["errors"]:
                    report["errors"].remove(previous)
                row.pop("progress_error", None)
                row["progress_refreshed"] = now()
                logger.info(f"已看剧集清理 {sub.name} 订阅进度已复核")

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
            mode, limit = cleanup_condition(self._config)
            disks = disk_rows(mounts, limit if mode == "storage" else None)
            errors.extend("目录或挂载不可用 " + name for name in failed)
        except Exception as exc:
            errors.append(reason(exc))
        return disks, subs, history, errors

    def get_page(self):
        return views.page(self._config, *self._data(), self.run_status()["data"], self.__class__.__name__)

    def get_dashboard_meta(self):
        return [{"key": "storage", "name": "已看剧集清理"}]

    def get_dashboard(self, key="storage", **kwargs):
        disks, _, history, _ = self._data()
        return (
            {"cols": 12, "md": 6},
            {"title": "已看剧集清理", "refresh": 120},
            views.dashboard(disks, history),
        )
