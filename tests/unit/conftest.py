"""单元测试共享夹具。

测试统一使用 ``tmp_workdir`` / ``working_dir``，而不是 pytest 的 ``tmp_path``：
沙箱环境可能锁定 pytest 临时目录，导致 fixture 初始化失败。这里在工作区内
用 ``pathlib`` + ``uuid`` 创建独立目录，测试结束后自行清理。
"""
from __future__ import annotations

import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def tmp_workdir() -> Iterator[Path]:
    """提供一个工作区内可读写、随用例自动清理的临时目录。"""
    path = Path(f".tmp-test-{uuid.uuid4().hex[:12]}").resolve()
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def working_dir(tmp_workdir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """提供临时目录并切换当前工作目录，测试结束后自动恢复。"""
    monkeypatch.chdir(tmp_workdir)
    return tmp_workdir
