"""Continuous hands-free streaming ASR engine using local vinput providers (default: WeChat WeType ASR).

Features:
- Adaptive ambient noise floor calibration (works reliably even with 0.10+ fan/mic noise floor)
- 0.5s rolling pre-speech buffer so the first syllable is never cut off
- Dual-signal endpointing: WeType partial-text stability (~0.85s) + adaptive energy drop
- Continuous live conversation loop: after each utterance commits, immediately listens for the next!
"""

from __future__ import annotations

import array
import base64
import collections
import json
import math
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

VINPUT_CONFIG_PATH = Path.home() / ".config" / "vinput" / "config.json"
DEFAULT_WETYPE_SCRIPT = Path.home() / ".local" / "share" / "vinput" / "providers" / "wetype" / "streaming"


@dataclass
class AsrProvider:
    id: str
    label: str
    command: list[str]
    env: dict[str, str]


def discover_providers() -> list[AsrProvider]:
    """Discover streaming ASR providers from ~/.config/vinput/config.json, preferring WeType."""
    providers: list[AsrProvider] = []
    seen: set[str] = set()

    if VINPUT_CONFIG_PATH.is_file():
        try:
            cfg = json.loads(VINPUT_CONFIG_PATH.read_text(encoding="utf-8"))
            raw_list = cfg.get("asr", {}).get("providers", [])
            for item in raw_list:
                if item.get("type") != "command":
                    continue
                pid = str(item.get("id", "")).strip()
                cmd = str(item.get("command", "")).strip()
                args = [str(a) for a in item.get("args", [])]
                if not pid or not cmd or not args:
                    continue
                if "streaming" not in pid and "streaming" not in args[0]:
                    continue
                if not Path(args[0]).is_file():
                    continue
                if "wetype" in pid:
                    label = "微信语音 (WeType)"
                elif "bailian" in pid:
                    label = "百炼语音 (Qwen3)"
                else:
                    label = pid
                env = {str(k): str(v) for k, v in (item.get("env") or {}).items()}
                providers.append(AsrProvider(id=pid, label=label, command=[cmd, *args], env=env))
                seen.add(pid)
        except Exception:
            pass

    if "provider.wetype.streaming" not in seen and DEFAULT_WETYPE_SCRIPT.is_file():
        providers.insert(
            0,
            AsrProvider(
                id="provider.wetype.streaming",
                label="微信语音 (WeType)",
                command=["python3", str(DEFAULT_WETYPE_SCRIPT)],
                env={},
            ),
        )

    providers.sort(key=lambda p: (0 if "wetype" in p.id else 1, p.id))
    return providers


def _pcm_rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return min(1.0, (math.sqrt(mean_sq) / 32768.0) * 6.0)


class _UtteranceBridge:
    """Single streaming utterance sent to WeType/Bailian JSONL process."""

    def __init__(
        self,
        provider: AsrProvider,
        on_partial: Callable[[str], None],
        on_final: Callable[[str], None],
        on_error: Callable[[str], None],
    ) -> None:
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_error = on_error

        self.latest_text = ""
        self.last_text_ts = 0.0
        self.final_emitted = False
        self.closed = False
        self._cancelled = False

        env = os.environ.copy()
        env.update(provider.env)
        self._proc = subprocess.Popen(
            provider.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    @property
    def alive(self) -> bool:
        return self._proc.poll() is None and not self.closed

    def send_pcm(self, chunk: bytes) -> bool:
        if not self.alive or self._proc.stdin is None:
            return False
        try:
            payload = json.dumps({"type": "audio", "audio_base64": base64.b64encode(chunk).decode("ascii")})
            self._proc.stdin.write(payload + "\n")
            self._proc.stdin.flush()
            return True
        except Exception:
            return False

    def finish(self) -> None:
        if self._proc.poll() is None and self._proc.stdin is not None:
            try:
                self._proc.stdin.write(json.dumps({"type": "finish"}) + "\n")
                self._proc.stdin.flush()
                self._proc.stdin.close()
            except Exception:
                pass
        self._reader.join(timeout=4.0)
        try:
            self._proc.wait(timeout=1.5)
        except Exception:
            self._proc.kill()
        for pipe in (self._proc.stdout, self._proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass
        if not self._cancelled and not self.final_emitted and self.latest_text:
            self.final_emitted = True
            self.on_final(self.latest_text)

    def cancel(self) -> None:
        self._cancelled = True
        if self._proc.poll() is None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write(json.dumps({"type": "cancel"}) + "\n")
                    self._proc.stdin.flush()
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                self._proc.terminate()
            except Exception:
                pass
        for pipe in (self._proc.stdout, self._proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass

    def _read_loop(self) -> None:
        assert self._proc.stdout is not None
        for raw_line in self._proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = ev.get("type")
            if etype == "partial":
                txt = str(ev.get("text", "")).strip()
                if txt and txt != self.latest_text:
                    self.latest_text = txt
                    self.last_text_ts = time.monotonic()
                    if not self._cancelled:
                        self.on_partial(txt)
            elif etype == "final":
                txt = str(ev.get("text", "")).strip()
                if txt and not self._cancelled and not self.final_emitted:
                    self.latest_text = txt
                    self.final_emitted = True
                    self.on_final(txt)
            elif etype == "closed":
                self.closed = True
                break
        rc = self._proc.wait()
        if rc not in (0, None) and not self._cancelled and not self.final_emitted and self._proc.stderr:
            try:
                raw_err = self._proc.stderr.read().strip()
            except Exception:
                raw_err = ""
            if raw_err:
                msg = raw_err.splitlines()[-1]
                try:
                    j = json.loads(msg)
                    msg = str(j.get("body") or j.get("error") or msg)
                except Exception:
                    pass
                self.on_error(f"语音识别服务异常：{msg[:80]}")


class ContinuousVoiceLoop:
    """Always-on hands-free conversation loop with adaptive VAD + WeType streaming ASR.

    - Calibrates ambient noise automatically on the fly.
    - Opens WeType stream as soon as you start talking (with 0.5s pre-roll so no word is lost).
    - Commits automatically ~0.85s after your spoken text stabilizes, then keeps listening!
    """

    def __init__(
        self,
        get_provider: Callable[[], AsrProvider | None],
        *,
        is_tts_speaking: Callable[[], bool],
        on_level: Callable[[float, bool], None],
        on_partial: Callable[[str], None],
        on_utterance: Callable[[str], None],
        on_error: Callable[[str], None],
        text_stable_secs: float = 0.55,
        silence_fallback_secs: float = 1.15,
    ) -> None:
        self.get_provider = get_provider
        self.is_tts_speaking = is_tts_speaking
        self.on_level = on_level
        self.on_partial = on_partial
        self.on_utterance = on_utterance
        self.on_error = on_error
        self.text_stable_secs = text_stable_secs
        self.silence_fallback_secs = silence_fallback_secs

        self._stop_ev = threading.Event()
        self._rec: subprocess.Popen[bytes] | None = None
        self._bridge: _UtteranceBridge | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_ev.is_set()

    def start(self) -> None:
        if self.running:
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(target=self._run, name="skydive-live-voice", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        with self._lock:
            rec = self._rec
            bridge = self._bridge
            self._bridge = None
        if rec and rec.poll() is None:
            try:
                rec.terminate()
            except Exception:
                pass
        if bridge:
            bridge.cancel()
        self.on_level(0.0, False)

    def force_commit(self) -> None:
        """Manually finish the currently active utterance immediately."""
        with self._lock:
            bridge = self._bridge
            self._bridge = None
        if bridge:
            threading.Thread(target=bridge.finish, daemon=True).start()

    def _run(self) -> None:
        consecutive_failures = 0
        while not self._stop_ev.is_set():
            started_ts = time.monotonic()
            try:
                rec = subprocess.Popen(
                    ["arecord", "-D", "default", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw", "-q"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as exc:
                self.on_error(f"无法打开麦克风（arecord）：{exc}")
                return

            with self._lock:
                self._rec = rec

            pre_roll: collections.deque[bytes] = collections.deque(maxlen=6)  # 0.6s pre-speech audio
            noise_floor = 0.08  # Initial estimate; adapts within first 0.5s
            warmup_frames = 0
            consecutive_loud = 0
            utterance_start_ts = 0.0
            last_loud_ts = 0.0
            tts_cooldown_until = 0.0

            assert rec.stdout is not None
            try:
                while not self._stop_ev.is_set():
                    chunk = rec.stdout.read(3200)  # 100ms @ 16kHz S16_LE mono
                    if not chunk:
                        break

                    now = time.monotonic()
                    rms = _pcm_rms(chunk)

                    # Echo guard: suspend listening while AI is speaking aloud (+0.35s tail)
                    if self.is_tts_speaking():
                        tts_cooldown_until = now + 0.35
                        pre_roll.clear()
                        consecutive_loud = 0
                        with self._lock:
                            active = self._bridge
                            self._bridge = None
                        if active:
                            active.cancel()
                        self.on_level(0.0, False)
                        continue

                    if now < tts_cooldown_until:
                        pre_roll.clear()
                        self.on_level(0.0, False)
                        continue

                    with self._lock:
                        active = self._bridge

                    # Adaptive speech threshold relative to ambient noise floor (higher SNR rejects room noise)
                    wake_thresh = max(0.075, min(0.70, noise_floor * 1.68 + 0.042))
                    sustain_thresh = max(0.055, min(0.60, noise_floor * 1.35 + 0.025))

                    # Visual level normalized above noise floor so meter looks crisp & alive
                    norm_level = max(0.0, min(1.0, (rms - noise_floor * 0.90) * 2.4))
                    self.on_level(norm_level, active is not None)

                    if active is None:
                        # Update ambient noise floor slowly during idle
                        if warmup_frames < 6:
                            noise_floor = (noise_floor * warmup_frames + rms) / (warmup_frames + 1)
                            warmup_frames += 1
                        elif rms < wake_thresh:
                            noise_floor = noise_floor * 0.94 + rms * 0.06

                        pre_roll.append(chunk)

                        if warmup_frames >= 4 and rms >= wake_thresh:
                            consecutive_loud += 1
                        else:
                            consecutive_loud = 0

                        # Require 3 consecutive frames (~300ms) above SNR threshold to ignore key clicks & coughs
                        if consecutive_loud >= 3:
                            provider = self.get_provider()
                            if provider is None:
                                consecutive_loud = 0
                                continue
                            try:
                                bridge = _UtteranceBridge(
                                    provider,
                                    on_partial=self.on_partial,
                                    on_final=self.on_utterance,
                                    on_error=self.on_error,
                                )
                            except Exception as exc:
                                self.on_error(f"启动语音识别失败：{exc}")
                                consecutive_loud = 0
                                time.sleep(0.5)
                                continue

                            for prev in pre_roll:
                                bridge.send_pcm(prev)
                            pre_roll.clear()

                            with self._lock:
                                self._bridge = bridge
                            utterance_start_ts = now
                            last_loud_ts = now
                            consecutive_loud = 0
                    else:
                        # Active utterance: stream PCM to WeType
                        if rms >= sustain_thresh:
                            last_loud_ts = now
                        else:
                            # Gently track noise floor downward if room got quieter
                            if rms < noise_floor:
                                noise_floor = noise_floor * 0.97 + rms * 0.03

                        ok = active.send_pcm(chunk)
                        elapsed = now - utterance_start_ts
                        silent_for = now - last_loud_ts
                        has_text = bool(active.latest_text)
                        text_stable_for = (now - active.last_text_ts) if has_text else 0.0

                        should_commit = False
                        should_discard = False

                        if not ok:
                            should_commit = has_text
                            should_discard = not has_text
                        elif has_text and text_stable_for >= self.text_stable_secs and silent_for >= 0.35:
                            # Fast commit: WeType text stopped changing + voice paused!
                            should_commit = True
                        elif has_text and text_stable_for >= (self.text_stable_secs + 0.50):
                            # Even in a noisy room, if text hasn't changed for 1.05s -> commit!
                            should_commit = True
                        elif not has_text and silent_for >= self.silence_fallback_secs and elapsed >= 1.5:
                            # False trigger (cough/bump with no recognized speech) -> discard cleanly
                            should_discard = True
                        elif elapsed >= 25.0:
                            should_commit = has_text
                            should_discard = not has_text

                        if should_commit or should_discard:
                            with self._lock:
                                if self._bridge is active:
                                    self._bridge = None
                            if should_commit:
                                # Finish in a worker thread so the mic loop NEVER blocks!
                                threading.Thread(target=active.finish, daemon=True).start()
                            else:
                                active.cancel()
                                self.on_partial("")
            finally:
                if rec.poll() is None:
                    try:
                        rec.terminate()
                        rec.wait(timeout=1.0)
                    except Exception:
                        try:
                            rec.kill()
                        except Exception:
                            pass
                try:
                    rec.stdout.close()
                except Exception:
                    pass
                with self._lock:
                    if self._rec is rec:
                        self._rec = None
                    bridge = self._bridge
                    self._bridge = None
                if bridge:
                    bridge.cancel()
                self.on_level(0.0, False)

            if self._stop_ev.is_set():
                break
            if time.monotonic() - started_ts > 5.0:
                consecutive_failures = 0
            else:
                consecutive_failures += 1
            if consecutive_failures >= 5:
                self.on_error("麦克风持续异常中断，已暂停语音监听")
                break
            time.sleep(0.8)
