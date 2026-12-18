from __future__ import annotations

import argparse
import logging
import os

from desk_agent.core.host.config import get_config
from desk_agent.core.host.logging_setup import open_rotating_file_handler
from desk_agent.tui.app import DeskTuiApp

_DEFAULT_TUI_LOG = "~/.desk/logs/tui.log"


# TUI 文件日志初始化：不写 stderr（避免干扰 Textual 渲染），只写滚动文件
def _setup_logging(level: str) -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.DEBUG))
    root.handlers.clear()
    handler, _error = open_rotating_file_handler(
        os.environ.get("DESK_TUI_LOG_FILE", _DEFAULT_TUI_LOG),
        max_bytes=5 * 1024 * 1024,
        backup_count=3,
    )
    if handler is None:
        # 日志文件不可用时静默降级（写 stderr 会破坏 Textual 界面），TUI 继续可用
        root.addHandler(logging.NullHandler())
        return
    handler.setFormatter(
        logging.Formatter(
            'level=%(levelname)s ts=%(asctime)s source=%(name)s msg="%(message)s"',
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    root.addHandler(handler)


# desk-tui 入口：解析 --replay 参数后启动 TUI 应用
def main() -> None:
    parser = argparse.ArgumentParser(prog="desk-tui", description="DeskAgent 个人桌面管家 TUI")
    parser.add_argument(
        "--replay",
        metavar="RUN_ID",
        help="Replay events from a past run on connect",
    )
    args = parser.parse_args()

    config = get_config()
    _setup_logging(config.logging.level)
    app = DeskTuiApp(config, replay_run_id=args.replay)
    app.run()


if __name__ == "__main__":
    main()
