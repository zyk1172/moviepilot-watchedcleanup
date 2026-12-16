"""Plugin hooks that differ between supported MoviePilot hosts."""

from importlib.util import find_spec

V3 = find_spec("app.sdk") is not None

if V3:
    from app.api.dependencies.auth import get_current_active_superuser
    from app.schemas.types import MessageType
    from app.sdk import scheduler
    from app.sdk.config import settings
    from app.sdk.logging import logger
    from app.sdk.services import MediaServerHelper

    if find_spec("app.sdk.plugin"):
        from app.sdk.plugin import _PluginBase
    else:
        from app.plugins import _PluginBase
else:
    from app.core.config import settings
    from app.db.user_oper import get_current_active_superuser
    from app.helper.mediaserver import MediaServerHelper
    from app.log import logger
    from app.plugins import _PluginBase
    from app.schemas.types import NotificationType as MessageType

    scheduler = None

__all__ = [
    "V3",
    "MediaServerHelper",
    "MessageType",
    "_PluginBase",
    "get_current_active_superuser",
    "logger",
    "scheduler",
    "settings",
]
