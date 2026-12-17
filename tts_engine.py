"""Streaming sentence-by-sentence Chinese neural TTS using edge-tts + ffplay."""

from __future__ import annotations

import os
import queue
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable

EDGE_TTS_BIN = Path.home() / ".local" / "bin" / "edge-tts"
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_RATE = "+15%"

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;\n])\s*")
_CLEAN_MD = re.compile(r"[`*#_~]+")


class StreamingTts:
    """Buffers streaming LLM deltas into short sentences and speaks them aloud immediately."""

    def __init__(
        self,
        *,
        voice: str = DEFAULT_VOICE,
        rate: str = DEFAULT_RATE,
        on_speaking: Callable[[bool], None] | None = None,
    ) -> None:
        self.voice = voice
        self.rate = rate
        self.on_speaking = on_speaking
        self.enabled = True

        self._q: queue.Queue[str | None] = queue.Queue()
        self._buf = ""
        self._buf_lock = threading.Lock()
        self._play_lock = threading.Lock()
        self._tts_proc: subprocess.Popen[bytes] | None = None
        self._play_proc: subprocess.Popen[bytes] | None = None
        self._speaking = False
        self._stopped = False
        self._gen = 0

        self._worker = threading.Thread(target=self._run, name="skydive-tts", daemon=True)
        self._worker.start()

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def feed(self, delta: str) -> None:
        """Feed streaming text delta; emits complete sentences to TTS immediately."""
        if not self.enabled or not delta:
            return
        with self._buf_lock:
            self._buf += delta
            parts = _SENTENCE_SPLIT.split(self._buf)
            if len(parts) > 1:
                for sent in parts[:-1]:
                    self._enqueue(sent)
                self._buf = parts[-1]
            elif len(self._buf) >= 48:
                # Split on comma if a sentence runs long so first audio plays fast
                m = re.search(r"[，,、：:]", self._buf[16:])
                if m:
                    cut = 16 + m.end()
                    self._enqueue(self._buf[:cut])
                    self._buf = self._buf[cut:]

    def flush(self) -> None:
        """Flush any remaining buffered text at end of turn."""
        if not self.enabled:
            with self._buf_lock:
                self._buf = ""
            return
        with self._buf_lock:
            rem = self._buf
            self._buf = ""
        if rem.strip():
            self._enqueue(rem)

    def speak_now(self, text: str) -> None:
        """Interrupt any current speech and immediately speak a short confirmation."""
        if not self.enabled or not text.strip():
            return
        self.interrupt()
        self._enqueue(text)

    def interrupt(self) -> None:
        """Immediately stop current speech and drop queued sentences."""
        with self._buf_lock:
            self._buf = ""
        self._gen += 1
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        with self._play_lock:
            for p in (self._play_proc, self._tts_proc):
                if p and p.poll() is None:
                    try:
                        p.terminate()
                    except Exception:
                        pass
        self._set_speaking(False)

    def shutdown(self) -> None:
        self._stopped = True
        self.interrupt()
        self._q.put(None)

    def _enqueue(self, raw: str) -> None:
        clean = _CLEAN_MD.sub("", raw).strip()
        if not clean:
            return
        self._q.put(clean)

    def _set_speaking(self, val: bool) -> None:
        if self._speaking != val:
            self._speaking = val
            if self.on_speaking:
                self.on_speaking(val)

    def _run(self) -> None:
        while not self._stopped:
            item = self._q.get()
            if item is None:
                break
            if not self.enabled or not EDGE_TTS_BIN.is_file():
                continue
            gen = self._gen
            self._speak_one(item, gen)
            if self._q.empty():
                self._set_speaking(False)

    def _speak_one(self, text: str, gen: int) -> None:
        fd, tmp_path = tempfile.mkstemp(prefix="skydive-tts-", suffix=".mp3")
        os.close(fd)
        tts: subprocess.Popen[bytes] | None = None
        play: subprocess.Popen[bytes] | None = None
        try:
            tts = subprocess.Popen(
                [
                    str(EDGE_TTS_BIN),
                    "--voice",
                    self.voice,
                    f"--rate={self.rate}",
                    "--text",
                    text,
                    "--write-media",
                    tmp_path,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self._play_lock:
                self._tts_proc = tts
            tts.wait(timeout=12)
            if gen != self._gen or tts.returncode != 0 or not os.path.getsize(tmp_path):
                return

            with self._play_lock:
                if gen != self._gen or self._stopped:
                    return
                self._set_speaking(True)
                play = subprocess.Popen(
                    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", tmp_path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._play_proc = play
            play.wait(timeout=30)
        except Exception:
            pass
        finally:
            with self._play_lock:
                for p in (tts, play):
                    if p is not None and p.poll() is None:
                        try:
                            p.terminate()
                            p.wait(timeout=0.5)
                        except Exception:
                            try:
                                p.kill()
                            except Exception:
                                pass
                if tts is not None and self._tts_proc is tts:
                    self._tts_proc = None
                if play is not None and self._play_proc is play:
                    self._play_proc = None
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
