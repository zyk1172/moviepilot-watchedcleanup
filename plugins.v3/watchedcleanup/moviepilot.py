"""MoviePilot V3 接入。只读整理历史，订阅变更复用宿主事务与事件。"""

from pathlib import Path, PurePosixPath

from app.chain.subscribe import SubscribeChain
from app.chain.subscribe.completion import SubscriptionActor
from app.db.oper.downloadhistory import DownloadHistoryOper
from app.db.oper.subscribe import SubscribeOper
from app.db.oper.transferhistory import TransferHistoryOper
from app.schemas.query import QueryPageRequest, TransferHistoryFilter
from app.schemas.types import MediaType, SystemConfigKey
from app.sdk.config import settings
from app.sdk.services import MediaServerHelper

from .evidence import PlexEvidence, current_record, eligible, record_for, snapshot
from .storage import VIDEO, Blocked, absolute, mappings


class MoviePilot:
    def __init__(self, systemconfig):
        self.system = systemconfig
        self.chain = SubscribeChain()
        self.history = TransferHistoryOper()
        self.download_history = DownloadHistoryOper()

    def choices(self):
        roots, downloads = set(), set()
        for item in self.system.get(SystemConfigKey.Directories) or []:
            if item.get("library_storage") == "local" and item.get("library_path"):
                roots.add(str(absolute(item["library_path"])))
            if item.get("storage") in ("local", None, "") and item.get("download_path"):
                downloads.add(str(absolute(item["download_path"])))
        return roots, downloads

    def directories(self, config):
        available, downloads = self.choices()
        chosen = config.get("roots")
        if not isinstance(chosen, list) or not chosen or not set(chosen) <= available:
            raise Blocked("请重新选择有效的 MP 本地媒体库目录")
        return set(chosen), downloads

    @staticmethod
    def subscriptions():
        return [sub for sub in SubscribeOper().list(state="R") if eligible(sub)]

    @staticmethod
    def plex(config):
        service = MediaServerHelper().get_service(name=config.get("server"), type_filter="plex")
        if not service:
            raise Blocked("请选择已启用的 Plex 服务器")
        return PlexEvidence(
            service.instance.get_plex(), (config.get("user") or "").strip(), mappings(config.get("mapping"))
        )

    def history_rows(self, filters):
        page = 1
        while True:
            rows, count = self.history.query(filters, QueryPageRequest(page=page, count=200))
            yield from rows
            if page * 200 >= count:
                return
            if not rows:
                raise Blocked("整理记录分页不完整")
            page += 1

    def records(self, sub):
        filters = TransferHistoryFilter(
            media_source=sub.media_source, media_id=sub.media_id, media_types=(MediaType.TV,), status=True
        )
        for row in self.history_rows(filters):
            if record := record_for(sub, row):
                yield record

    def check_record(self, sub, record):
        rows = self.history_rows(TransferHistoryFilter(dest=record.dest, status=True))
        matches = []
        for row in rows:
            match = record_for(sub, row)
            if match is None:
                raise Blocked("库文件的整理记录归属冲突")
            matches.append(match)
        if current_record(matches) != record:
            raise Blocked("库文件对应的当前整理记录已改变")

    def torrent_for(self, record, downloads):
        """识别源文件所属的任务，下载区缺失种子信息时无法按单集处理。"""
        candidates = set()
        if record.downloader and record.download_hash:
            candidates.add((record.downloader, record.download_hash))
        for item in self.download_history.get_files_by_fullpath(record.src):
            if item.state != 1:
                continue
            if not item.downloader or not item.download_hash:
                raise Blocked("下载记录缺少种子标识")
            candidates.add((item.downloader, item.download_hash.lower()))
        if len(candidates) > 1:
            raise Blocked("源文件关联多个下载任务")
        if candidates:
            (torrent,) = candidates
            if (record.downloader and record.downloader != torrent[0]) or (
                record.download_hash and record.download_hash != torrent[1]
            ):
                raise Blocked("下载记录与整理记录的种子标识不一致")
            return torrent
        if (
            record.downloader
            or record.download_hash
            or (record.local_source and any(absolute(record.src).is_relative_to(root) for root in downloads))
        ):
            raise Blocked("无法确认下载文件所属的种子")
        return None

    def torrent_videos(self, torrent):
        """实时读取完整的种子文件清单，包括未下载或未整理的分集。"""
        downloader, download_hash = torrent
        matches = [
            task
            for task in self.chain.list_torrents(
                hashs=[download_hash], downloader=downloader, include_all_tags=True
            )
            or []
            if task.downloader == downloader and (task.hash or "").lower() == download_hash
        ]
        if not matches:
            matches = [
                task
                for task in self.chain.list_torrents(
                    hashs=[download_hash], downloader=None, include_all_tags=True
                )
                or []
                if task.downloader and (task.hash or "").lower() == download_hash
            ]
        if not matches:
            raise Blocked(f"原下载器「{downloader}」及已启用下载器均未返回该种子任务")
        if len(matches) != 1:
            raise Blocked("找到多项相同哈希的种子任务，无法唯一核对文件清单")
        (task,) = matches
        if not task.save_path:
            raise Blocked(f"下载器「{task.downloader}」未返回该任务的保存路径")
        save_path = absolute(str(task.save_path))
        files = self.chain.torrent_files(download_hash, downloader=task.downloader)
        if not files:
            raise Blocked("无法读取完整的种子文件清单")
        extensions = VIDEO | {extension.lower() for extension in settings.RMT_MEDIAEXT}
        videos = set()
        for item in files:
            name = item.name
            path = PurePosixPath(name)
            if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name or "\0" in name:
                raise Blocked("种子文件清单包含无效路径")
            if path.suffix.lower() in extensions:
                videos.add(str(Path(save_path, path)))
        if not videos:
            raise Blocked("种子文件清单没有可识别的视频")
        return videos

    def get(self, sid):
        return self.chain.subscription_repository.get(sid)

    def advance(self, sub, target):
        """在宿主锁定当前行后重新校验，防止覆盖人工操作或重新创建的订阅。"""

        def rebase(current):
            if (
                not eligible(current)
                or snapshot(current) != snapshot(sub)
                or target <= (current.start_episode or 1)
            ):
                return {}
            return {"start_episode": target}

        actor = SubscriptionActor(
            name=sub.username or "", owner_identity=sub.owner_identity, is_superuser=False
        )
        with self.chain.sync_subscription_mutation_scope() as mutation:
            change = mutation.update(sub.id, {"start_episode": target}, actor, scene="update", rebase=rebase)
        if not change or not change.business_committed or change.snapshot.start_episode != target:
            raise Blocked("起始集未提交，请核对订阅状态和归属")

    def refresh(self, sub):
        info = self.chain.refresh_subscribe_progress(sub, scene="watchedcleanup")
        if not info.get("updated") and info.get("reason") != "unchanged":
            messages = {
                "recognize_failed": "MP 暂时无法获取剧集元数据",
                "media_query_failed": "MP 暂时无法查询媒体库中的剧集",
                "resolve_missing_failed": "MP 暂时无法核对缺集",
            }
            raise Blocked(messages.get(info.get("reason"), "MP 暂时无法重算缺集"))
