"""IPC 通信安全单元测试：run 文件、自签证书与 TLS 握手、防重放校验。"""
from __future__ import annotations

import asyncio
import os
import ssl
import time
from pathlib import Path

import pytest

from desk_agent.core.transport import runfile, tls
from desk_agent.core.transport.socket_server import check_seq, check_ts


def _daemon_info(
    token: str = "tok-123",
    *,
    port: int = 7437,
    pid: int = 42,
    cert_sha256: str | None = None,
) -> runfile.DaemonInfo:
    return runfile.DaemonInfo(
        token=token,
        port=port,
        pid=pid,
        started_at="2026-05-16T00:00:00Z",
        version="0.0.1",
        cert_sha256=cert_sha256,
    )


def test_runfile_roundtrip(tmp_workdir: Path) -> None:
    info = _daemon_info(cert_sha256="a" * 64)
    runfile.write_daemon_file(info, run_dir=tmp_workdir)
    got = runfile.read_daemon_file(run_dir=tmp_workdir)
    assert got is not None
    assert got.token == "tok-123"
    assert got.port == 7437
    assert got.pid == 42
    assert got.cert_sha256 == "a" * 64

    if os.name != "nt":  # Windows 无 POSIX 权限位
        assert (tmp_workdir / "daemon.json").stat().st_mode & 0o777 == 0o600

    runfile.remove_daemon_file(run_dir=tmp_workdir)
    assert runfile.read_daemon_file(run_dir=tmp_workdir) is None


def test_runfile_missing_returns_none(tmp_workdir: Path) -> None:
    assert runfile.read_daemon_file(run_dir=tmp_workdir) is None


def test_runfile_corrupt_returns_none(tmp_workdir: Path) -> None:
    (tmp_workdir / "daemon.json").write_text("{not json", encoding="utf-8")
    assert runfile.read_daemon_file(run_dir=tmp_workdir) is None


def test_token_rotation(tmp_workdir: Path) -> None:
    runfile.write_daemon_file(
        _daemon_info("aaa", port=1, pid=1), run_dir=tmp_workdir
    )
    first = runfile.read_daemon_file(run_dir=tmp_workdir)
    assert first is not None
    assert first.token == "aaa"

    # daemon 重启 → 新 token 覆盖旧 token
    runfile.write_daemon_file(
        _daemon_info("bbb", port=2, pid=2), run_dir=tmp_workdir
    )
    second = runfile.read_daemon_file(run_dir=tmp_workdir)
    assert second is not None
    assert second.token == "bbb"


def test_new_token_is_random_and_long_enough() -> None:
    first, second = runfile.new_token(), runfile.new_token()
    assert first != second
    assert len(first) >= 32  # 256-bit urlsafe


def test_check_seq() -> None:
    # 严格递增才通过
    assert check_seq(0, 1)[0]
    assert check_seq(5, 6)[0]
    # 重复 / 回退 / 缺失 / 非 int 均拒绝
    assert not check_seq(5, 5)[0]
    assert not check_seq(5, 4)[0]
    assert not check_seq(5, None)[0]
    assert not check_seq(5, "6")[0]  # type: ignore[arg-type]


def test_check_ts() -> None:
    now = int(time.time())
    assert check_ts(now)[0]
    assert check_ts(now - 30)[0]
    assert not check_ts(now - 600)[0]  # 过期
    assert not check_ts(now + 600)[0]  # 未来
    assert not check_ts(None)[0]
    assert not check_ts("123")[0]  # type: ignore[arg-type]


async def test_self_signed_cert_and_tls_handshake(tmp_workdir: Path) -> None:
    """生成自签证书，服务端/客户端 SSLContext 完成一次回环 TLS 握手（证书固定）。"""
    key_path = tmp_workdir / "desk.key"
    cert_path = tmp_workdir / "desk.crt"
    fingerprint = tls.generate_self_signed(
        ["127.0.0.1", "localhost"], key_path, cert_path
    )
    assert len(fingerprint) == 64  # SHA-256 hex
    assert key_path.exists() and cert_path.exists()
    if os.name != "nt":
        assert key_path.stat().st_mode & 0o777 == 0o600

    sctx = tls.server_context(cert_path, key_path)
    cctx = tls.client_context(cert_path.read_text(encoding="utf-8"))

    received: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = await reader.read(5)
        received.append(data)
        writer.write(b"pong")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=sctx)
    try:
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=cctx)
        try:
            writer.write(b"hello")
            await writer.drain()
            assert await reader.read(4) == b"pong"
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        server.close()
        await server.wait_closed()

    assert received == [b"hello"]


async def test_client_context_rejects_other_cert(tmp_workdir: Path) -> None:
    """客户端以证书 A 为信任锚时，服务端出示证书 B 必须握手失败（pinning 生效）。"""
    cert_a = tmp_workdir / "a.crt"
    key_a = tmp_workdir / "a.key"
    cert_b = tmp_workdir / "b.crt"
    key_b = tmp_workdir / "b.key"
    tls.generate_self_signed(["127.0.0.1"], key_a, cert_a)
    tls.generate_self_signed(["127.0.0.1"], key_b, cert_b)

    sctx = tls.server_context(cert_b, key_b)
    cctx = tls.client_context(cert_a.read_text(encoding="utf-8"))
    server = await asyncio.start_server(
        lambda r, w: None, "127.0.0.1", 0, ssl=sctx
    )
    try:
        port = server.sockets[0].getsockname()[1]
        with pytest.raises((ssl.SSLError, ConnectionError, TimeoutError)):
            await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port, ssl=cctx), timeout=5.0
            )
    finally:
        server.close()
        await server.wait_closed()
