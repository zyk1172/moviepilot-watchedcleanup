"""宿主 -p tests.conftest 提供隔离数据库、运行时组合和禁止真实网络的夹具。"""

from pathlib import Path

import pytest
from app.testing.bootstrap import prepare_v3_backend

prepare_v3_backend(Path(__file__).resolve().parents[1])


@pytest.fixture
def ui_nodes():
    """按渲染顺序展开 Vuetify JSON，供测试定位实际绑定。"""

    def walk(nodes):
        for node in nodes:
            yield node
            yield from walk(node.get("content", ()))

    return walk
