"""session 领域测试共享 fixture：每个用例独立的磁盘 store 与默认 manager。"""
from __future__ import annotations

from pathlib import Path

import pytest

from desk_agent.core.session.manager import SessionManager
from desk_agent.core.session.store import SessionStore
from tests.unit.core.session.support import make_manager


@pytest.fixture
def store(tmp_workdir: Path) -> SessionStore:
    return SessionStore(tmp_workdir)


@pytest.fixture
def manager(store: SessionStore) -> SessionManager:
    return make_manager(store)
