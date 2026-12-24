"""Legacy subscription identities and compare-and-set writes."""

from types import SimpleNamespace

from app.db.models.subscribe import Subscribe
from app.schemas.event import SubscribeModifiedEventData
from app.schemas.types import EventType
from sqlalchemy import String, case, cast, or_, select, update

from .evidence import eligible, snapshot
from .platform import V3, logger
from .storage import Blocked

if V3:
    from app.db.session import get_session_factory
    from app.sdk.events import eventmanager
else:
    from app.core.event import eventmanager
    from app.db import SessionFactory

    def get_session_factory():
        return SessionFactory


LEGACY_IDS = {
    "themoviedb": "tmdbid",
    "douban": "doubanid",
    "bangumi": "bangumiid",
    "anilist": "anilistid",
}


def legacy_identity(row):
    source = getattr(row, "media_source", None)
    media_id = getattr(row, "media_id", None)
    if source and media_id:
        return ("themoviedb" if source == "tmdb" else source), str(media_id)
    if not source and not media_id:
        for provider, field in LEGACY_IDS.items():
            if value := getattr(row, field, None):
                return provider, str(value)
    return None, None


def media_columns(model):
    """Expose the same canonical identity as legacy_identity for a SQL comparison."""
    providers = {
        provider: getattr(model, field) for provider, field in LEGACY_IDS.items() if hasattr(model, field)
    }
    sources, ids = [], []
    if hasattr(model, "media_source"):
        source, media_id = model.media_source, model.media_id
        has_source = source.is_not(None) & (source != "")
        has_id = media_id.is_not(None) & (media_id != "")
        sources.append((has_source & has_id, case((source == "tmdb", "themoviedb"), else_=source)))
        ids.append((has_source & has_id, media_id))
        sources.append((has_source | has_id, None))
        ids.append((has_source | has_id, None))
    for provider, column in providers.items():
        present = column != ("" if provider == "douban" else 0)
        sources.append((present, provider))
        ids.append((present, cast(column, String)))
    return case(*sources), case(*ids)


def normalize_row(row):
    if row is None:
        return None
    data = {column.key: getattr(row, column.key) for column in row.__table__.columns}
    data["media_source"], data["media_id"] = legacy_identity(row)
    return SimpleNamespace(**data)


def select_media(model, sub):
    source, ident = str(sub.media_source), str(sub.media_id)
    matches = []
    if hasattr(model, "media_source"):
        providers = ("themoviedb", "tmdb") if source == "themoviedb" else (source,)
        matches.append(model.media_source.in_(providers) & (model.media_id == ident))
    if (field := LEGACY_IDS.get(source)) and hasattr(model, field):
        if field == "doubanid":
            matches.append(getattr(model, field) == ident)
        elif ident.isdecimal():
            matches.append(getattr(model, field) == int(ident))
    return select(model).where(or_(*matches)) if matches else select(model).where(False)


def v2_subscription(key):
    with get_session_factory()() as session:
        return normalize_row(session.get(Subscribe, key))


def advance_legacy(sub, target):
    """Check ownership and scope within the same transaction as the conditional write."""
    with get_session_factory().begin() as session:
        current = session.get(Subscribe, sub.id, with_for_update=True)
        identity = current if V3 else normalize_row(current)
        if not eligible(identity) or snapshot(identity) != snapshot(sub) or target <= (sub.start_episode or 1):
            raise Blocked("订阅状态或起始集已变化")
        fields = (
            "name",
            "year",
            "date",
            "season",
            "type",
            "state",
            "start_episode",
            "total_episode",
            "username",
            "episode_group",
            "best_version",
            "best_version_full",
            "save_path",
            "manual_total_episode",
            "media_source",
            "media_id",
            "activity_key",
            "owner_identity",
            *LEGACY_IDS.values(),
        )
        guards = [getattr(Subscribe, key) == getattr(current, key) for key in fields if hasattr(Subscribe, key)]
        old = current.to_dict()
        result = session.execute(
            update(Subscribe).where(Subscribe.id == sub.id, *guards).values(start_episode=target)
        )
        if result.rowcount != 1:
            raise Blocked("起始集未提交，请核对订阅状态和归属")
    try:
        eventmanager.send_event(
            EventType.SubscribeModified,
            SubscribeModifiedEventData(
                subscribe_id=sub.id,
                old_subscribe_info=old,
                subscribe_info={**old, "start_episode": target},
                scene="update",
            ).to_dict(),
        )
    except Exception as exc:
        logger.warning(f"已看剧集清理发送订阅变更事件失败（{type(exc).__name__}）")
