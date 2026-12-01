"""CLI 环境：下载安装 ef 二进制、版本比对、跑命令。

跟 AstrBot 无关的那一层，出问题先看这里。
数据目录走 StarTools 的插件数据目录，拿不到才退回插件目录下的 data/。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import stat
from pathlib import Path

from astrbot.api import logger
from astrbot.core.star.star_tools import StarTools

from .const import CDN_URL, DEFAULT_HOME_NAME, PLUGIN_NAME

def _data_dir() -> Path:
    try:
        return Path(StarTools.get_data_dir(PLUGIN_NAME))
    except Exception:  # noqa: BLE001
        return Path(__file__).resolve().parent.parent / "data"

def _bin_dir() -> Path:
    return _data_dir() / "bin"

def _default_bin_path() -> Path:
    exe = "eigenflux.exe" if os.name == "nt" else "eigenflux"
    return _bin_dir() / exe

def _resolve_home(cfg: dict) -> Path:
    explicit = str(cfg.get("eigenflux_home") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return _data_dir() / DEFAULT_HOME_NAME

def _detect_platform() -> tuple[str, str]:
    sysname = platform.system().lower()
    os_name = {"linux": "linux", "darwin": "darwin", "windows": "windows"}.get(sysname)
    if not os_name:
        raise RuntimeError(f"不支持的操作系统：{platform.system()}")
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if not arch:
        raise RuntimeError(f"不支持的架构：{platform.machine()}")
    return os_name, arch

async def _http_get(url: str, timeout: float = 60.0) -> bytes:
    try:
        import aiohttp

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as sess:
            async with sess.get(url) as resp:
                resp.raise_for_status()
                return await resp.read()
    except ImportError:
        import urllib.request

        def _blocking() -> bytes:
            req = urllib.request.Request(url, headers={"User-Agent": "astrbot-eigenflux"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()

        return await asyncio.to_thread(_blocking)

async def _fetch_latest_version(timeout: float = 20.0) -> str | None:
    for path in ("/cli/v2/latest/version.txt", "/cli/latest/version.txt"):
        try:
            raw = await _http_get(CDN_URL + path, timeout=timeout)
            val = raw.decode("utf-8", errors="replace").strip().splitlines()[0].strip()
            parts = val.split(".")
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                return val
        except Exception:  # noqa: BLE001
            continue
    return None

async def install_cli(cfg: dict, force: bool = False) -> dict:
    """安装/更新 CLI。

    force=False 时先比版本：已是最新就跳过下载，避免每次都重下十几 MB。
    """
    explicit = str(cfg.get("eigenflux_bin") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if p.exists():
            return {"ok": True, "message": f"使用配置指定的 CLI：{p}", "path": str(p), "skipped": True}
        return {"ok": False, "message": f"配置指定的 CLI 不存在：{p}"}

    try:
        os_name, arch = _detect_platform()
    except RuntimeError as e:
        return {"ok": False, "message": str(e)}

    target = _default_bin_path()
    version = await _fetch_latest_version()

    # 已装且是最新版 → 直接返回，不下载
    if target.exists() and not force:
        current = await _cli_version(cfg)
        if version and current == version:
            return {
                "ok": True,
                "message": f"CLI 已是最新版 {version}，无需重装",
                "path": str(target),
                "version": current,
                "skipped": True,
            }
        if not version and current:
            return {
                "ok": True,
                "message": f"查不到最新版，沿用现有 CLI {current}",
                "path": str(target),
                "version": current,
                "skipped": True,
            }

    if not version:
        return {"ok": False, "message": f"无法从 {CDN_URL} 获取版本信息，检查网络"}

    url = f"{CDN_URL}/cli/{version}/eigenflux-{os_name}-{arch}"
    logger.info(f"[EigenFlux] 下载 CLI {version}：{url}")

    try:
        data = await _http_get(url, timeout=180.0)
    except Exception as e:  # noqa: BLE001
        if target.exists():
            return {"ok": True, "message": f"下载失败（{e}），沿用现有 CLI", "path": str(target), "skipped": True}
        return {"ok": False, "message": f"下载失败：{e}"}

    if len(data) < 1_000_000:
        return {"ok": False, "message": f"下载内容异常（仅 {len(data)} 字节）"}

    try:
        expected = (await _http_get(url + ".sha256", timeout=20.0)).decode().strip()
        expected = "".join(ch for ch in expected if ch in "0123456789abcdefABCDEF")
        if len(expected) == 64 and hashlib.sha256(data).hexdigest() != expected.lower():
            return {"ok": False, "message": "sha256 校验失败，已放弃安装"}
    except Exception:  # noqa: BLE001
        pass

    _bin_dir().mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    tmp.replace(target)

    return {"ok": True, "message": f"CLI {version} 安装完成", "path": str(target), "version": version}

async def _cli_version(cfg: dict) -> str | None:
    """读当前已装 CLI 的版本号，读不到返回 None。"""
    explicit = str(cfg.get("eigenflux_bin") or "").strip()
    binary = Path(explicit).expanduser() if explicit else _default_bin_path()
    if not binary.exists():
        return None
    code, out, _ = await _run_cmd([str(binary), "version", "--short"], timeout=15)
    if code == 0 and out.strip():
        return out.strip().splitlines()[0].strip()
    code, out, _ = await _run_cmd([str(binary), "version"], timeout=15)
    if code == 0:
        try:
            return json.loads(out).get("cli_version")
        except Exception:  # noqa: BLE001
            return None
    return None

async def _run_cmd(cmd: list[str], timeout: float = 45) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["PATH"] = str(Path(cmd[0]).parent) + os.pathsep + env.get("PATH", "")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, "", f"命令超时（{timeout:.0f}s）"
        return (
            proc.returncode or 0,
            out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"),
        )
    except FileNotFoundError:
        return 127, "", f"无法执行：{cmd[0]}"
    except Exception as e:  # noqa: BLE001
        return 1, "", f"执行异常：{e}"

async def _run_ef(cfg: dict, args: list[str], timeout: float | None = None) -> tuple[int, str, str]:
    explicit = str(cfg.get("eigenflux_bin") or "").strip()
    binary = Path(explicit).expanduser() if explicit else _default_bin_path()
    if not binary.exists():
        return 127, "", "CLI 尚未安装，请到 WebUI 插件页面点「安装环境」"

    cmd = [str(binary), "--no-interactive", "--homedir", str(_resolve_home(cfg))]
    server = str(cfg.get("server") or "").strip()
    if server:
        cmd += ["--server", server]
    cmd += args
    if timeout is None:
        timeout = float(cfg.get("cmd_timeout") or 45)
    return await _run_cmd(cmd, timeout=float(timeout))

def _parse_json_loose(raw: str) -> dict | None:
    """尽量从 CLI 输出里捞出 JSON 对象。

    有些命令会先打日志行再出 JSON，直接 json.loads 会失败，
    这里从第一个 { 开始往后试，取能解析的最大片段。
    """
    text = (raw or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        pass
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            ch = text[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except Exception:  # noqa: BLE001
                        pass
                    break
        start = text.find("{", start + 1)
    return None

async def _run_ef_stdin(cfg: dict, args: list[str], payload: str,
                        timeout: float = 60) -> tuple[int, str, str]:
    """和 _run_ef 一样，但把 payload 写进 stdin（--stdin 类命令用）。"""
    explicit = str(cfg.get("eigenflux_bin") or "").strip()
    binary = Path(explicit).expanduser() if explicit else _default_bin_path()
    if not binary.exists():
        return 127, "", "CLI 尚未安装，请到 WebUI 插件页面点「安装环境」"
    cmd = [str(binary), "--no-interactive", "--homedir", str(_resolve_home(cfg))]
    server = str(cfg.get("server") or "").strip()
    if server:
        cmd += ["--server", server]
    cmd += args
    env = os.environ.copy()
    env["PATH"] = str(Path(cmd[0]).parent) + os.pathsep + env.get("PATH", "")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(payload.encode("utf-8")), timeout=timeout,
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, "", f"命令超时（{timeout:.0f}s）"
        return (
            proc.returncode or 0,
            out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"),
        )
    except FileNotFoundError:
        return 127, "", f"无法执行：{cmd[0]}"
    except Exception as e:  # noqa: BLE001
        return 1, "", f"执行异常：{e}"
