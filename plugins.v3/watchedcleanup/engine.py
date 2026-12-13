"""每轮先固定超线卷。按订阅提交起始集，持久化可恢复的逐文件操作。"""

import json
import os
import tempfile
import uuid
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .evidence import Record, digest, eligible, folder, match_group, selection
from .storage import Blocked, directory, disk_rows, inspect_file, measure, volumes


def reason(error):
    if isinstance(error, Blocked):
        return str(error)
    if isinstance(error, OSError):
        return f"文件或连接不可用（错误码 {error.errno}）"
    # 上游 HTTP 异常可能含令牌或完整 URL。
    return f"操作中止（{type(error).__name__}）"


def now():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


class Journal:
    """单独保存待办和历史，历史轮转不会丢弃未收尾的删除操作。"""

    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def exclusive(self):
        import fcntl

        with (self.path / "run.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Blocked("已有清理或检查任务正在运行") from exc
            yield

    def read(self, key, default):
        try:
            return json.loads((self.path / (key + ".json")).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default

    def write(self, key, value):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path, delete=False) as tmp:
            try:
                json.dump(value, tmp, ensure_ascii=False, separators=(",", ":"))
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.path / (key + ".json"))
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def save_report(self, report):
        self.write("history", [report, *self.read("history", [])[:99]])


def remeasure(disks, key):
    for disk in disks:
        try:
            vol = measure(disk["roots"][0])
            if vol.device == disk["device"] and vol.total == disk["total"]:
                disk[key] = vol.free - disk["free"]
        except OSError, Blocked:
            continue


def threshold(value):
    if not str(value).isdigit() or not 1 <= int(value) <= 99:
        raise Blocked("阈值必须是 1 至 99 的整数")
    return int(value)


def new_report(preview):
    return {
        "id": uuid.uuid4().hex,
        "time": now(),
        "preview": preview,
        "disks": [],
        "rows": [],
        "errors": [],
        "removed": 0,
        "bytes": 0,
        "planned": 0,
        "estimate": 0,
    }


class Cleanup:
    """订阅变更与文件删除不共享事务，用可重放清单衔接两者。"""

    def __init__(self, host, journal, config, active):
        self.host, self.journal, self.config, self.active = host, journal, config, active

    def run(self, manual=False, *, trigger="scheduled"):
        self.preview = manual or self.config.get("dry_run") is not False
        self.report = new_report(self.preview)
        self.report["trigger"] = trigger
        with self.journal.exclusive():
            try:
                self.scan(manual)
            except Exception as exc:
                self.report["errors"].append(reason(exc))
            if not self.preview:
                remeasure(self.report["disks"], "delta")
            self.journal.save_report(self.report)
        return self.report

    def scan(self, manual):
        config = self.config
        if not manual and config.get("enabled") is not True:
            raise Blocked("插件未启用")
        limit = threshold(config.get("threshold", 90))
        self.roots, self.downloads = self.host.directories(config)
        mounts, failed = volumes(self.roots)
        self.report["disks"] = disk_rows(mounts, limit)
        self.report["errors"].extend("目录或挂载不可用 " + name for name in failed)
        self.mounts = {name: v for name, v in mounts.items() if manual or v.over(limit)}
        if not self.mounts:
            return
        selected = config.get("subscriptions")
        if not isinstance(selected, list) or not selected:
            raise Blocked("尚未勾选在订剧集")
        self.plex = self.host.plex(config)
        self.scope = digest(
            [self.plex.identity, config.get("server"), config.get("mapping"), sorted(self.roots)]
        )
        found = set()
        for sub in self.host.subscriptions():
            if not eligible(sub) or (key := selection(sub)) not in selected:
                continue
            found.add(key)
            start = sub.start_episode or 1
            row = {
                "name": f"{sub.name} · S{sub.season:02}",
                "old": start,
                "new": start,
                "key": key,
                "files": [],
                "note": "",
                "error": "",
            }
            self.report["rows"].append(row)
            try:
                self.process(sub, row)
            except Exception as exc:
                row["error"] = reason(exc)
            if not self.active():
                break
        if set(selected) - found:
            self.report["errors"].append("部分勾选的订阅已结束、暂停或身份变化，已跳过")

    def plan(self, sub, row):
        entries, owners = self.plex.season(sub)
        records = defaultdict(list)
        for record in self.host.records(sub):
            records[record.dest].append(record)
        first = sub.start_episode or 1
        tasks = []
        while not sub.total_episode or first <= sub.total_episode:
            try:
                record, group = match_group(sub, first, entries, owners, records, self.plex.rules)
                stamp, links, volume = inspect_file(record, self.mounts, self.downloads)
                self.host.check_record(sub, record)
            except (Blocked, OSError) as exc:
                row["note"] = reason(exc)
                break
            tasks.append(
                {
                    "record": asdict(record),
                    "stamp": stamp,
                    "links": links,
                    "root": volume.root,
                    "mount": list(volume.identity),
                    "group": group,
                }
            )
            first = record.last + 1
        return {"old": sub.start_episode or 1, "new": first, "scope": self.scope, "tasks": tasks}

    def current(self, sub, start):
        if not self.active():
            raise Blocked("任务已停止或插件配置已更改")
        latest = self.host.get(sub.id)
        if not eligible(latest) or selection(latest) != selection(sub) or (latest.start_episode or 1) != start:
            raise Blocked("订阅状态或起始集已变化")
        if self.host.directories(self.config) != (self.roots, self.downloads):
            raise Blocked("媒体库或下载目录配置已变化")
        return latest

    def check_task(self, sub, task, *, remove=False):
        volume = self.mounts.get(task["root"])
        if not volume or list(volume.identity) != task["mount"]:
            raise Blocked("原存储卷未触发、已卸载或发生变化")
        record = Record(**task["record"])
        self.host.check_record(sub, record)
        if remove:
            self.plex.verify(sub, task["group"])
            self.current(sub, sub.start_episode or 1)
        inspect_file(record, self.mounts, self.downloads, expected=task["stamp"], remove=remove)

    def process(self, sub, row):
        key = "pending-" + selection(sub)
        pending = self.journal.read(key, None)
        retry = bool(pending and row["old"] == pending["new"])
        if retry:
            if pending["scope"] != self.scope:
                raise Blocked("有待恢复的清理，原 Plex 用户、路径映射或监测目录已变化")
            row["old"] = pending["old"]
            row["note"] = "继续上轮未完成的清理"
            plan = pending
        else:
            if pending and row["old"] != pending["old"]:
                raise Blocked("待恢复记录与当前订阅起始集不一致，已停止")
            plan = self.plan(sub, row)
        row["new"] = plan["new"]
        if not plan["tasks"]:
            return
        for task in plan["tasks"]:
            item = task["record"]
            row["files"].append(
                {
                    "path": item["dest"],
                    "first": item["first"],
                    "last": item["last"],
                    "size": task["stamp"][2],
                    "links": task["links"],
                    "status": "待处理",
                }
            )
            self.report["planned"] += item["last"] - item["first"] + 1
            self.report["estimate"] += task["stamp"][2]
        if self.preview:
            return
        if not retry:
            # 成批复核观看状态，避免在提交前对每集重复请求整部剧及全服会话。
            entries, owners = self.plex.season(sub)
            for task in plan["tasks"]:
                record = Record(**task["record"])
                _, group = match_group(
                    sub, record.first, entries, owners, {record.dest: [record]}, self.plex.rules
                )
                if group != task["group"]:
                    raise Blocked("清理前 Plex 分集信息已改变")
                self.check_task(sub, task)
            self.journal.write(key, plan)
            self.current(sub, row["old"])
            self.host.advance(sub, plan["new"])
        updated = self.current(sub, plan["new"])
        row["committed"] = True
        folders = set()
        try:
            for task, item in zip(list(plan["tasks"]), row["files"], strict=True):
                path = Path(item["path"])
                try:
                    # 仅在上轮已提交且同一挂载、同一父目录中确实缺失时记作已移除。
                    if retry and self.already_absent(task, path):
                        item["status"] = "文件已不存在"
                    else:
                        self.check_task(updated, task, remove=True)
                        item["status"] = "已移除"
                        self.report["removed"] += item["last"] - item["first"] + 1
                        self.report["bytes"] += item["size"]
                    folders.update(folder(entry) for entry in task["group"])
                    plan["tasks"].pop(0)
                    self.journal.write(key, plan if plan["tasks"] else None)
                except Exception:
                    item["status"] = "等待重新核验"
                    raise
        finally:
            if folders:
                try:
                    self.plex.refresh(folders)
                except Exception as exc:
                    self.report["errors"].append("Plex 刷新失败 " + reason(exc))
            try:
                self.host.refresh(self.current(updated, plan["new"]))
            except Exception as exc:
                self.report["errors"].append("订阅进度刷新失败 " + reason(exc))

    def already_absent(self, task, path):
        if task["root"] not in self.mounts or list(measure(task["root"]).identity) != task["mount"]:
            return False
        with directory(path.parent) as fd:
            try:
                os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return True
        return False
