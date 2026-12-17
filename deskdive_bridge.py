"""Persistent bridge to the native DeskDive Rust desktop-control engine."""

from __future__ import annotations

import codecs
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

DESKDIVE_BIN = Path.home() / ".local" / "bin" / "deskdive"
DESKDIVE_CONFIG = Path.home() / ".config" / "deskdive" / "config.toml"

MODEL_PROFILES: list[tuple[str, str]] = [
    ("fast", "精准极速 · Gemini 4 Hydrogen"),
    ("carbon", "轻量 · Gemini 4 Carbon"),
    ("mimo", "备选 · MiMo v2.6 Pro"),
    ("neon", "强推理 · Gemini 4 Neon"),
]


def read_active_profile(config_path: Path = DESKDIVE_CONFIG) -> str:
    if not config_path.is_file():
        return "fast"
    text = config_path.read_text(encoding="utf-8")
    m = re.search(r'^\s*brain\s*=\s*"([^"]+)"', text, flags=re.M)
    return m.group(1) if m else "fast"


def write_active_profile(profile: str, config_path: Path = DESKDIVE_CONFIG) -> None:
    if not config_path.is_file():
        return
    text = config_path.read_text(encoding="utf-8")
    updated, count = re.subn(
        r'^(\s*brain\s*=\s*)"[^"]+"',
        rf'\1"{profile}"',
        text,
        count=1,
        flags=re.M,
    )
    if count:
        config_path.write_text(updated, encoding="utf-8")


class DeskDiveBridge:
    """Manages a persistent `deskdive run --text-only` process with streaming output and auto-recovery."""

    def __init__(
        self,
        *,
        on_state: Callable[[str, str], None],
        on_text: Callable[[str], None],
        on_turn_end: Callable[[], None],
        on_notice: Callable[[str, bool], None],
    ) -> None:
        self.on_state = on_state
        self.on_text = on_text
        self.on_turn_end = on_turn_end
        self.on_notice = on_notice

        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._state = "idle"
        self._stopping = False
        self._has_stream_text = False
        self._gen = 0

    @property
    def state(self) -> str:
        return self._state

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        """Start (or restart) the persistent DeskDive engine."""
        with self._lock:
            self._stopping = False
            self._gen += 1
            gen = self._gen
            old = self._proc
            self._proc = None

        if old is not None:
            self._kill_proc(old)

        if not DESKDIVE_BIN.is_file():
            self._set_state("stopped", "未找到 deskdive")
            self.on_notice(f"找不到 DeskDive 可执行文件：{DESKDIVE_BIN}", True)
            return

        cmd = [str(DESKDIVE_BIN), "run", "--config", str(DESKDIVE_CONFIG), "--text-only"]
        env = os.environ.copy()
        env.setdefault("DISPLAY", ":0")

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
        except Exception as exc:
            self._set_state("stopped", "启动失败")
            self.on_notice(f"启动 DeskDive 失败：{exc}", True)
            return

        with self._lock:
            if gen != self._gen:
                self._kill_proc(proc)
                return
            self._proc = proc
            self._has_stream_text = False

        self._set_state("starting", "连接中...")
        threading.Thread(target=self._read_stdout, args=(proc, gen), name="dd-stdout", daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(proc, gen), name="dd-stderr", daemon=True).start()

    def send_command(self, text: str) -> bool:
        """Send a natural-language command to DeskDive, auto-resuming if paused by user takeover."""
        cleaned = " ".join(text.strip().splitlines()).strip()
        if not cleaned:
            return False

        with self._lock:
            proc = self._proc
            state = self._state

        if proc is None or proc.poll() is not None:
            self.start()
            for _ in range(30):
                if self._state == "ready":
                    break
                time.sleep(0.05)
            with self._lock:
                proc = self._proc
                state = self._state

        if proc is None or proc.stdin is None or proc.poll() is not None:
            self.on_notice("DeskDive 引擎尚未就绪，请稍后重试。", True)
            return False

        try:
            if state == "paused":
                proc.stdin.write(b"/resume\n")
                proc.stdin.flush()
                time.sleep(0.08)
            proc.stdin.write((cleaned + "\n").encode("utf-8"))
            proc.stdin.flush()
            return True
        except Exception as exc:
            self.on_notice(f"发送指令失败：{exc}", True)
            self.start()
            return False

    def resume(self) -> None:
        with self._lock:
            proc = self._proc
        if proc and proc.stdin and proc.poll() is None:
            try:
                proc.stdin.write(b"/resume\n")
                proc.stdin.flush()
            except Exception:
                self.start()

    def stop_current_and_reset(self, *, quiet: bool = False) -> None:
        """Immediately halt the running DeskDive action and spin up a clean Ready session."""
        if not quiet:
            self.on_notice("已中止当前操作，恢复就绪...", False)
        threading.Thread(target=self.start, daemon=True).start()

    def shutdown(self) -> None:
        with self._lock:
            self._stopping = True
            self._gen += 1
            proc = self._proc
            self._proc = None
        if proc is not None:
            self._kill_proc(proc)

    def switch_profile(self, profile: str) -> None:
        write_active_profile(profile)
        label = dict(MODEL_PROFILES).get(profile, profile)
        self.on_notice(f"已切换模型为 {label}", False)
        if self.is_running:
            threading.Thread(target=self.start, daemon=True).start()

    def _set_state(self, code: str, label: str) -> None:
        self._state = code
        self.on_state(code, label)

    def _kill_proc(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.poll() is not None:
            return
        try:
            if proc.stdin:
                proc.stdin.write(b"quit\n")
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=0.8)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _read_stdout(self, proc: subprocess.Popen[bytes], gen: int) -> None:
        assert proc.stdout is not None
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            chunk = os.read(proc.stdout.fileno(), 1024)
            if not chunk:
                break
            if gen != self._gen:
                return
            text = decoder.decode(chunk)
            if text:
                self._has_stream_text = True
                self.on_text(text)

    def _read_stderr(self, proc: subprocess.Popen[bytes], gen: int) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            if gen != self._gen:
                return
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            low = line.lower()
            if line.startswith("Type a command,"):
                continue
            if line == "Ready":
                if self._has_stream_text:
                    self._has_stream_text = False
                    self.on_turn_end()
                self._set_state("ready", "就绪")
            elif line == "Listening":
                self._set_state("listening", "聆听中")
            elif line == "Running":
                self._set_state("running", "执行中...")
            elif line.startswith("Paused"):
                if self._has_stream_text:
                    self._has_stream_text = False
                    self.on_turn_end()
                self._set_state("paused", "已暂停（人工接管）")
            elif "review" in low or line == "Reviewing" or "confirm" in low:
                self._set_state("reviewing", "等待点击确认")
                self.on_notice("高危操作等待确认：请点击顶部悬浮条上的 Confirm 或 Cancel。", False)
            elif line == "Stopped" or "terminated" in low:
                if self._has_stream_text:
                    self._has_stream_text = False
                    self.on_turn_end()
                self._set_state("stopped", "已急停")
                if not self._stopping and gen == self._gen:
                    self.on_notice("已触发急停（连按两次 Esc），正在自动恢复...", False)
                    threading.Thread(target=self._delayed_restart, args=(gen,), daemon=True).start()
            elif "Use /resume after a pause" in line:
                continue
            else:
                self.on_notice(line, True)

        rc = proc.wait()
        if not self._stopping and gen == self._gen and self._state != "stopped":
            self._set_state("stopped", f"引擎重连中 ({rc})")
            threading.Thread(target=self._delayed_restart, args=(gen,), daemon=True).start()

    def _delayed_restart(self, gen: int) -> None:
        time.sleep(0.4)
        if not self._stopping and gen == self._gen:
            self.start()
