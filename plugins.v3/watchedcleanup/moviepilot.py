"""MoviePilot V3 接入。只读整理历史，订阅变更复用宿主事务与事件。"""

from app.chain.subscribe import SubscribeChain
from app.chain.subscribe.completion import SubscriptionActor
from app.db.oper.subscribe import SubscribeOper
from app.db.oper.transferhistory import TransferHistoryOper
from app.schemas.query import QueryPageRequest, TransferHistoryFilter
from app.schemas.types import MediaType, SystemConfigKey
from app.sdk.services import MediaServerHelper

from .evidence import PlexEvidence, current_record, eligible, record_for, snapshot
from .storage import Blocked, absolute, mappings


class MoviePilot:
    def __init__(self, systemconfig):
        self.system = systemconfig
        self.chain = SubscribeChain()
        self.history = TransferHistoryOper()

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
        info = self.chain.refresh_subscribe_progress(sub)
        if not info.get("updated") and info.get("reason") != "unchanged":
            raise Blocked("MP 暂时无法重算缺集，请稍后检查")
