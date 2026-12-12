"""宿主 -p tests.conftest 提供隔离数据库、运行时组合和禁止真实网络的夹具。"""

from pathlib import Path

from app.testing.bootstrap import prepare_v3_backend

prepare_v3_backend(Path(__file__).resolve().parents[1])
