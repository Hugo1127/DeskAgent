# 单元测试

本目录下的测试不连接真实 daemon / LLM，可按子系统直接运行。目录按**被测模块的领域**组织，
新增测试先找对应目录和文件，而不是在 `tests/unit/` 根目录继续追加 `test_xxx.py`。

```text
tests/unit/
├── conftest.py                  # 共享夹具：tmp_workdir / working_dir
├── core/
│   ├── compact/                 # 上下文压缩与图片估算
│   ├── engine/                  # ExecutionContext
│   ├── events/                  # EventWriter 事件落盘与隔离
│   ├── host/                    # 运行环境探测、prompt 注入与 AgentLoop 接线
│   ├── llm/                     # 图片内容块构造与脱敏
│   ├── permissions/             # policy / manager / preview / storage
│   ├── session/                 # 列表、历史、时间线、取消（含集成场景）
│   ├── skills/                  # loader / runtime / tools / workflow / builtin / list 命令
│   ├── tasks/                   # 统一 task 工具
│   ├── tools/                   # 路径安全、read_image 工具
│   └── transport/               # IPC 鉴权、run 文件、TLS、SocketServer
├── tui/                         # 假 client + 事件工厂驱动的 TUI 测试
└── web/                         # FastAPI REST 端点测试（桩桥接）
```

## 约定

- **按模块拆分行为测试**：纯策略、会话生命周期、工具调用与端到端接线分开；共享替身和
  事件工厂放到同目录的 `support.py` / `conftest.py`，不要在多个测试文件里重复定义。
- **优先合并机械重复**：同一行为的多个输入优先用 `pytest.mark.parametrize`；只保留真正
  不同的语义场景，不要把多个无关行为塞进一个难读的大参数表。
- **临时目录用共享夹具**：使用 `tmp_workdir`（仅需目录）或 `working_dir`（并 chdir）。
  不要使用 pytest 的 `tmp_path`，也不要再各自创建临时目录；沙箱环境可能锁定 pytest
  临时目录。`monkeypatch` 会恢复环境变量 / cwd，夹具会自动清理目录。
- **路径安全测试要两层都覆盖**：真实工具层的拒绝行为（`core/tools/test_path_guards.py`）与
  dry-run 预览层的拒绝行为（`core/permissions/test_preview.py`）职责不同，均需保留。
- **TUI 测试**：通过 `tui` fixture 获得已启动的 `TuiSession`，使用 `start_run()`、`handle()`、
  `press()`、`wait_for()` 以及 `support.py` 中的事件工厂；不要真实启动 daemon 或终端。
- **覆盖优先**：删除的只能是重复断言 / 重复场景，安全屏障、缓存隔离、取消清理、路径校验、
  证书固定、事件归属、显式 Skill 注入等行为都需要有对应断言。新增功能时同步补充对应领域测试。

## 运行

```bash
uv run pytest tests/unit -q
# 或
.venv\Scripts\python.exe -m pytest tests/unit -p no:cacheprovider -q

uv run ruff check tests
```
