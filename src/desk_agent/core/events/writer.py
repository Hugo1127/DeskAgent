from __future__ import annotations

import logging
from pathlib import Path
from typing import IO

from pydantic import BaseModel

from desk_agent.core.events.bus import EventBus

logger = logging.getLogger(__name__)


class EventWriter:
    def __init__(self, path: Path, *, run_id: str = "") -> None:
        self._path = path
        self._file: IO[str] | None = None
        # 只写本 run（及其子 Agent）的事件：多个会话可并行运行，共享 EventBus 上会同时
        # 出现其他 run 的事件，不能全部落到本 run 的 events.jsonl（否则 timeline 会串会话）。
        self._run_id = run_id
        self._run_ids: set[str] = {run_id} if run_id else set()

    # 打开事件文件（追加模式），供 async with 使用
    async def __aenter__(self) -> EventWriter:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self._path, "a", encoding="utf-8")
        return self

    # 关闭事件文件
    async def __aexit__(self, *args: object) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    # 将事件序列化为 JSON 行并写入文件，写入失败时记录日志但不抛出异常
    async def handle(self, event: BaseModel) -> None:
        if self._file is None:
            return
        if self._run_ids and not self._owns_event(event):
            return
        try:
            self._file.write(event.model_dump_json() + "\n")
            self._file.flush()
        except (OSError, ValueError) as e:
            logger.error("EventWriter: failed to write event: %s", e)

    # 判断事件是否属于本 run：自身事件，或 parent_run_id 指向本 run/已登记子 run 的子 Agent 事件。
    # 子 Agent 开始时把子 run_id 加入集合，之后其 run.* / tool.* / permission.* 事件一并归档。
    def _owns_event(self, event: BaseModel) -> bool:
        event_run_id = getattr(event, "run_id", None)
        if isinstance(event_run_id, str) and event_run_id in self._run_ids:
            return True
        parent_run_id = getattr(event, "parent_run_id", None)
        if isinstance(parent_run_id, str) and parent_run_id in self._run_ids:
            if isinstance(event_run_id, str) and event_run_id:
                self._run_ids.add(event_run_id)
            return True
        return False

    # 将 handle 注册为 bus 的订阅者
    def subscribe(self, bus: EventBus) -> None:
        bus.subscribe(self.handle)
