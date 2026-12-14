"""按触发条件筛选清理范围，提交起始集并记录可恢复的逐文件操作。"""

import json
import os
import tempfile
import uuid
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .evidence import PlexShowMissing, Record, current_record, digest, eligible, folder, match_group, selection
from .moviepilot import TorrentInventory
from .storage import Blocked, directory, disk_rows, inspect_file, measure, volumes

PROGRESS_FAILURE = "订阅进度刷新失败 "


def reason(error):
    if isinstance(error, Blocked):
        return str(error)
    if isinstance(error, OSError):
        return f"文件或连接不可用（错误码 {error.errno}）"
    # 上游 HTTP 异常可能含令牌或完整 URL。
    return f"操作中止（{type(error).__name__}）"


def now():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def progress_failures(report):
    """定位待复核的订阅，旧报告只有唯一一条已提交的订阅时才可恢复。"""
    if report["preview"]:
        return []
    committed = [row for row in report["rows"] if row.get("committed")]
    pending = [(row, row["progress_error"]) for row in committed if row.get("progress_error")]
    if not pending and len(committed) == 1:
        legacy = [message for message in report["errors"] if message.startswith(PROGRESS_FAILURE)]
        if len(legacy) == 1:
            pending.append((committed[0], legacy[0]))
    return pending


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


def cleanup_condition(config):
    """仅验证当前选中的条件，旧配置保留按存储使用率执行的规则。"""
    mode = config.get("trigger_mode", "storage")
    if mode == "storage":
        raw, maximum, message = config.get("threshold", 90), 99, "存储阈值必须是 1 至 99 的整数"
    elif mode == "episodes":
        raw, maximum, message = config.get("episode_threshold", 20), 99999, "在库集数必须是 1 至 99999 的整数"
    else:
        raise Blocked("请选择有效的清理触发条件")
    raw = str(raw)
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 5 or not 1 <= int(raw) <= maximum:
        raise Blocked(message)
    return mode, int(raw)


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
        mode, limit = cleanup_condition(config) if not manual else (None, None)
        self.report["condition"] = {"mode": mode, "limit": limit}
        self.roots, self.downloads = self.host.directories(config)
        mounts, failed = volumes(self.roots)
        storage_limit = limit if mode == "storage" else None
        self.report["disks"] = disk_rows(mounts, storage_limit)
        self.report["errors"].extend("目录或挂载不可用 " + name for name in failed)
        self.mounts = (
            mounts
            if storage_limit is None
            else {name: volume for name, volume in mounts.items() if volume.over(storage_limit)}
        )
        if not self.mounts:
            return
        selected = config.get("subscriptions")
        if not isinstance(selected, list) or not selected:
            raise Blocked("尚未勾选在订剧集")
        self.plex = None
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
                self.process(sub, row, limit if mode == "episodes" else None)
            except Exception as exc:
                row["error"] = reason(exc)
            if not self.active():
                break
        if set(selected) - found:
            self.report["errors"].append("部分勾选的订阅已结束、暂停或身份变化，已跳过")

    def connect_plex(self):
        if self.plex is None:
            config = self.config
            self.plex = self.host.plex(config)
            self.scope = digest(
                [self.plex.identity, config.get("server"), config.get("mapping"), sorted(self.roots)]
            )

    def records_by_path(self, sub):
        records = defaultdict(list)
        for record in self.host.records(sub):
            records[record.dest].append(record)
        return records

    def count_episodes(self, sub, records):
        """按当前订阅范围统计实际存在的分集，同一集的多个版本只算一次。"""
        first = sub.start_episode or 1
        episodes = set()
        for matches in records.values():
            try:
                record = current_record(matches)
                last = min(record.last, sub.total_episode) if sub.total_episode else record.last
                begin = max(first, record.first)
                if begin > last:
                    continue
                inspect_file(record, self.mounts, self.downloads)
                self.host.check_record(sub, record)
            except Blocked, OSError:
                continue
            episodes.update(range(begin, last + 1))
        return len(episodes)

    def plan(self, sub, row, records):
        start = sub.start_episode or 1
        first = start
        organized = [record for matches in records.values() for record in matches if record.last >= start]
        try:
            entries, owners = self.plex.season(sub)
        except PlexShowMissing:
            if organized:
                raise
            entries, owners = {}, {}
        tasks = []
        inventories = TorrentInventory()
        while not sub.total_episode or first <= sub.total_episode:
            try:
                if entries.get(first):
                    record, group = match_group(
                        sub, first, entries, owners, records, self.plex.rules, self.roots
                    )
                    stamp, links, volume = inspect_file(record, self.mounts, self.downloads)
                    history = None
                else:
                    matches = [record for record in organized if record.first <= first <= record.last]
                    if not matches:
                        self.report_gap(sub, row, first, entries, organized)
                        break
                    if len(matches) != 1 or matches[0].first != matches[0].last or owners.get(matches[0].dest):
                        raise Blocked("Plex 分集缺失，无法确认唯一的已整理单集")
                    record = matches[0]
                    stamp, links, volume = inspect_file(record, self.mounts, self.downloads, absent=True)
                    history = self.plex.watched_history(sub, record)
                    group = []
                self.host.check_record(sub, record)
            except (Blocked, OSError) as exc:
                row["note"] = reason(exc) if entries.get(first) else f"E{first:02}：{reason(exc)}"
                break
            try:
                torrent = self.host.verified_torrent(sub, record, self.downloads, inventories)
            except (Blocked, OSError) as exc:
                if not history:
                    row["retained_torrent"] = True
                    row["note"] = f"第 {first} 集整包保留：{reason(exc)}"
                    break
                # 库文件已经缺失，无需按种子删除。归属不明时，不用它补足其他文件的整包证据。
                torrent = None
            tasks.append(
                {
                    "record": asdict(record),
                    "stamp": stamp,
                    "links": links,
                    "root": volume.root,
                    "mount": list(volume.identity),
                    "group": group,
                    "history": history,
                    "torrent": list(torrent) if torrent else None,
                }
            )
            first = record.last + 1
        tasks, packs = self.keep_complete_packs(tasks, row, inventories.manifests)
        return {
            "old": start,
            "new": tasks[-1]["record"]["last"] + 1 if tasks else start,
            "scope": self.scope,
            "tasks": tasks,
            "packs": packs,
        }

    @staticmethod
    def report_gap(sub, row, episode, entries, organized):
        later = [choices for number, choices in entries.items() if number > episode]
        downloaded = any(str(value).isdecimal() and int(value) == episode for value in sub.note or [])
        if not downloaded and not later and not any(record.last > episode for record in organized):
            row["boundary"] = "waiting"
            row["note"] = f"E{episode:02} 起暂无 Plex 分集或 MP 整理记录，等待入库。"
            return
        row["boundary"] = "gap"
        watched = sum(len(choices) == 1 and choices[0]["watched"] for choices in later)
        row["note"] = f"E{episode:02} 在 Plex 与 MP 整理记录中均缺失，起始集停在此处。"
        if downloaded:
            row["note"] += "MP 的订阅进度仍记为已下载。"
        if watched:
            row["note"] += f"其后有 {watched} 集在 Plex 标记为已看，本轮仍保留。"

    def keep_complete_packs(self, tasks, row, inventories):
        """整包需要完全落在可清理的连续区间内，截断时也保留所有跨越截断点的种子。"""
        groups = defaultdict(list)
        for index, task in enumerate(tasks):
            if task["torrent"]:
                groups[tuple(task["torrent"])].append(index)
        cutoff = len(tasks)
        for torrent, positions in groups.items():
            sources = {tasks[index]["record"]["src"] for index in positions}
            if positions[0] < cutoff and inventories[torrent] != sources:
                cutoff = positions[0]
                row["note"] = (
                    f"第 {tasks[cutoff]['record']['first']} 集整包保留：种子内仍有未看完或尚未核实的分集"
                )
        for positions in reversed(list(groups.values())):
            if positions[0] < cutoff <= positions[-1]:
                cutoff = positions[0]
                row["note"] = f"第 {tasks[cutoff]['record']['first']} 集整包保留：同一种子跨越可清理范围"
        if cutoff < len(tasks):
            row["retained_torrent"] = True
            row.pop("boundary", None)
        packs = [
            {"torrent": list(torrent), "videos": sorted(inventories[torrent])}
            for torrent, positions in groups.items()
            if positions[0] < cutoff
        ]
        return tasks[:cutoff], packs

    def verify_packs(self, sub, plan, *, retry=False):
        """复核所有会移除文件的种子，以及参与这些整包核验的缺失分集。"""
        packs = {tuple(pack["torrent"]): set(pack["videos"]) for pack in plan.get("packs", [])}
        pending_torrents = set()
        inventories = TorrentInventory()
        for task in plan["tasks"]:
            record = Record(**task["record"])
            expected = tuple(task.get("torrent") or ()) or None
            if task.get("history"):
                if expected is None:
                    continue
            elif retry and self.already_absent(task, Path(record.dest)):
                continue
            current = self.host.verified_torrent(sub, record, self.downloads, inventories)
            if current != expected:
                raise Blocked("种子归属已变化或缺少整包核验记录")
            if current is not None:
                if record.src not in packs.get(current, set()):
                    raise Blocked("源文件缺少完整的种子清单核验记录")
                pending_torrents.add(current)
        for torrent in pending_torrents:
            if packs.get(torrent) != inventories.manifests.get(torrent):
                raise Blocked("种子文件清单已变化，整包保留")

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
            raise Blocked("原存储卷不在本轮清理范围、已卸载或发生变化")
        record = Record(**task["record"])
        if remove:
            self.plex.verify(sub, task["group"])
            self.current(sub, sub.start_episode or 1)
        self.host.check_record(sub, record)
        inspect_file(record, self.mounts, self.downloads, expected=task["stamp"], remove=remove)

    def check_missing(self, sub, task, entries, owners):
        record = Record(**task["record"])
        if entries.get(record.first) or owners.get(record.dest):
            raise Blocked("Plex 分集重新出现，需重新核对")
        self.check_absence(record, task)
        self.host.check_record(sub, record)
        if self.plex.watched_history(sub, record) != task["history"]:
            raise Blocked("Plex 观看历史已变化")

    def check_absence(self, record, task):
        _, _, volume = inspect_file(record, self.mounts, self.downloads, absent=True)
        if volume.root != task["root"] or list(volume.identity) != task["mount"]:
            raise Blocked("缺失库文件的挂载已变化")

    def process(self, sub, row, episode_limit):
        key = "pending-" + selection(sub)
        pending = self.journal.read(key, None)
        retry = bool(pending and row["old"] == pending["new"])
        if retry:
            self.connect_plex()
            if pending["scope"] != self.scope:
                raise Blocked("有待恢复的清理，原 Plex 用户、路径映射或监测目录已变化")
            row["old"] = pending["old"]
            row["note"] = "继续上轮未完成的清理"
            plan = pending
        else:
            if pending and row["old"] != pending["old"]:
                raise Blocked("待恢复记录与当前订阅起始集不一致，已停止")
            records = self.records_by_path(sub)
            if episode_limit is not None:
                row["episode_count"] = self.count_episodes(sub, records)
                if row["episode_count"] <= episode_limit:
                    row["note"] = f"当前在库 {row['episode_count']} 集，未超过 {episode_limit} 集。"
                    return
            self.connect_plex()
            plan = self.plan(sub, row, records)
        row["new"] = plan["new"]
        if not plan["tasks"]:
            return
        for task in plan["tasks"]:
            item = task["record"]
            missing = bool(task.get("history"))
            row["files"].append(
                {
                    "path": item["dest"],
                    "first": item["first"],
                    "last": item["last"],
                    "size": 0 if missing else task["stamp"][2],
                    "links": task["links"],
                    "status": "已看且库文件缺失" if missing else "待处理",
                }
            )
            if not missing:
                self.report["planned"] += item["last"] - item["first"] + 1
                self.report["estimate"] += task["stamp"][2]
        if self.preview:
            return
        if not retry:
            self.verify_packs(sub, plan)
            # 成批复核观看状态，避免在提交前对每集重复请求整部剧及全服会话。
            entries, owners = self.plex.season(sub)
            for task in plan["tasks"]:
                if task.get("history"):
                    self.check_missing(sub, task, entries, owners)
                    continue
                record = Record(**task["record"])
                _, group = match_group(
                    sub, record.first, entries, owners, {record.dest: [record]}, self.plex.rules, self.roots
                )
                if group != task["group"]:
                    raise Blocked("清理前 Plex 分集信息已改变")
                self.check_task(sub, task)
            self.journal.write(key, plan)
            self.current(sub, row["old"])
            self.host.advance(sub, plan["new"])
        updated = self.current(sub, plan["new"])
        row["committed"] = True
        self.verify_packs(updated, plan, retry=retry)
        unchecked_packs = defaultdict(list)
        for task in plan["tasks"]:
            if task.get("torrent"):
                unchecked_packs[tuple(task["torrent"])].append(task)
        folders = set()
        try:
            for task, item in zip(list(plan["tasks"]), row["files"], strict=True):
                path = Path(item["path"])
                try:
                    # 仅在上轮已提交且同一挂载、同一父目录中确实缺失时记作已移除。
                    if task.get("history"):
                        if retry:
                            entries, owners = self.plex.season(updated)
                            self.check_missing(updated, task, entries, owners)
                        self.check_absence(Record(**task["record"]), task)
                    elif retry and self.already_absent(task, path):
                        item["status"] = "文件已不存在"
                    else:
                        if task.get("torrent"):
                            siblings = unchecked_packs.pop(tuple(task["torrent"]), [])
                            for sibling in siblings:
                                if sibling.get("history"):
                                    self.check_absence(Record(**sibling["record"]), sibling)
                                    continue
                                if retry and self.already_absent(sibling, Path(sibling["record"]["dest"])):
                                    continue
                                self.plex.verify(updated, sibling["group"])
                                self.check_task(updated, sibling)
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
                row["progress_error"] = PROGRESS_FAILURE + reason(exc)
                self.report["errors"].append(row["progress_error"])

    def already_absent(self, task, path):
        if task["root"] not in self.mounts or list(measure(task["root"]).identity) != task["mount"]:
            return False
        with directory(path.parent) as fd:
            try:
                os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return True
        return False
