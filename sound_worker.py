# -*- coding: utf-8 -*-
"""
Luồng phát Âm thanh Cảnh báo Độc lập (Giai đoạn 2 - Mục 2.2)
sound_worker.py: Chạy trên luồng nền (Daemon Thread), không chặn giao diện PyQt6.
- Mức Vàng ("Có vật trong vùng cảnh báo"): bíp ngắn mỗi 1.5 giây.
- Mức Đỏ ("Nguy cơ va chạm"): bíp dồn dập mỗi 0.4 giây.
- Hỗ trợ công tắc tắt tiếng (Mute) tức thời.
"""

import io
import math
import queue
import re
import struct
import sys
import time
import threading
import wave

try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

from alert_engine import AlertSeverity


def build_beep_wav_bytes(freq: int = 1600, duration_ms: int = 150, sample_rate: int = 44100, volume: float = 0.85) -> bytes:
    """Sinh âm bíp PCM WAV trong bộ nhớ để phát ổn định qua loa Windows (kể cả khi winsound.Beep bị tắt)."""
    n_samples = max(1, int(sample_rate * max(10, int(duration_ms)) / 1000.0))
    fade = max(1, int(sample_rate * 0.008))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        two_pi_f = 2.0 * math.pi * float(freq) / float(sample_rate)
        amp = 32767.0 * max(0.05, min(1.0, float(volume)))
        for i in range(n_samples):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i > n_samples - fade:
                env = (n_samples - i) / fade
            val = int(amp * env * math.sin(two_pi_f * i))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def format_vietnamese_speech(message: str) -> str:
    """Chuẩn hóa câu cảnh báo để giọng đọc tiếng Việt phát âm tự nhiên (vd: '0.7 mét' -> '0 phẩy 7 mét')."""
    txt = str(message or "").strip()
    if not txt:
        return ""
    txt = txt.replace("(Radar)", "").replace(" / ", ", ").replace("/", ", ")
    # Đổi dấu chấm thập phân giữa hai chữ số thành 'phẩy'
    txt = re.sub(r"(\d+)\.(\d+)", r"\1 phẩy \2", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def bind_vietnamese_sapi_voice(speaker) -> str:
    """
    Gắn giọng tiếng Việt bản địa (Microsoft An - vi-VN trong Windows Speech_OneCore hoặc SAPI5)
    cho đối tượng SAPI.SpVoice. Trả về tên giọng đã chọn, hoặc chuỗi rỗng nếu máy không có giọng Việt.
    """
    if speaker is None:
        return ""
    # 1. Ưu tiên kho giọng Windows OneCore (Windows 10/11 cài sẵn 'Microsoft An - Vietnamese (Vietnam)')
    try:
        import win32com.client
        cat = win32com.client.Dispatch("SAPI.SpObjectTokenCategory")
        cat.SetId(r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices", False)
        tokens = cat.EnumerateTokens()
        for i in range(tokens.Count):
            tok = tokens.Item(i)
            tid = str(getattr(tok, "Id", "") or "")
            desc = str(tok.GetDescription() or "")
            if "viVN" in tid or "vi-VN" in desc or "Vietnamese" in desc:
                speaker.Voice = tok
                return desc or tid
    except Exception:
        pass

    # 2. Dự phòng: kiểm tra danh sách SAPI5 chuẩn
    try:
        voices = speaker.GetVoices()
        for i in range(voices.Count):
            tok = voices.Item(i)
            tid = str(getattr(tok, "Id", "") or "")
            desc = str(tok.GetDescription() or "")
            if "viVN" in tid or "vi-VN" in desc or "Vietnamese" in desc:
                speaker.Voice = tok
                return desc or tid
    except Exception:
        pass

    return ""


class SoundWorker:
    """Luồng phát âm thanh cảnh báo (WAV + tùy chọn giọng nói chỉ hướng tiếng Việt SAPI/OneCore) độc lập"""

    def __init__(self, is_muted: bool = False, voice_enabled: bool = False):
        self._is_muted = is_muted
        self._voice_enabled = bool(voice_enabled)
        self._current_severity = AlertSeverity.SAFE
        self._running = True
        self._lock = threading.Lock()
        self._wav_cache = {}
        self._voice_queue: "queue.Queue[str]" = queue.Queue(maxsize=2)
        self._last_voice_t = 0.0

        self._thread = threading.Thread(target=self._worker_loop, daemon=True, name="SoundWorkerThread")
        self._thread.start()
        self._voice_thread = None

    def set_severity(self, severity: str) -> None:
        """Cập nhật mức cảnh báo hiện tại từ AlertStateMachine"""
        with self._lock:
            self._current_severity = severity

    def set_voice_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._voice_enabled = bool(enabled)

    def is_voice_enabled(self) -> bool:
        with self._lock:
            return self._voice_enabled

    def announce_directional_alert(self, message: str, cooldown_sec: float = 3.2) -> None:
        """Phát thông báo giọng nói chỉ hướng nguy hiểm (khởi tạo luồng SAPI lười biếng, có cooldown chống lặp)."""
        if not message:
            return
        with self._lock:
            if self._is_muted or not self._voice_enabled or not self._running:
                return
            now = time.monotonic()
            if (now - self._last_voice_t) < cooldown_sec:
                return
            self._last_voice_t = now
            if self._voice_thread is None or not self._voice_thread.is_alive():
                self._voice_thread = threading.Thread(target=self._voice_loop, daemon=True, name="VoiceAlertThread")
                self._voice_thread.start()
        try:
            if self._voice_queue.full():
                try:
                    self._voice_queue.get_nowait()
                except queue.Empty:
                    pass
            self._voice_queue.put_nowait(str(message))
        except Exception:
            pass

    def _voice_loop(self) -> None:
        speaker = None
        com_inited = False
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            com_inited = True
            sp = win32com.client.Dispatch("SAPI.SpVoice")
            vi_voice = bind_vietnamese_sapi_voice(sp)
            if vi_voice:
                sp.Rate = 1
                sp.Volume = 100
                speaker = sp
            else:
                # Không dùng giọng tiếng Anh đọc chữ tiếng Việt bị méo; giữ nguyên còi bíp WAV rõ ràng
                speaker = None
        except Exception:
            speaker = None

        while self._running:
            try:
                msg = self._voice_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if not self._running:
                break
            with self._lock:
                if self._is_muted or not self._voice_enabled:
                    continue
            if speaker is not None:
                spoken = format_vietnamese_speech(msg)
                if spoken:
                    try:
                        # SVSFlagsAsync (1) | SVSFPurgeBeforeSpeak (2) = 3: ngắt câu cũ nếu có cảnh báo mới hơn
                        speaker.Speak(spoken, 3)
                    except Exception:
                        pass

        speaker = None
        if com_inited:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def set_muted(self, muted: bool) -> None:
        """Bật / tắt chế độ im lặng (Mute)"""
        with self._lock:
            self._is_muted = bool(muted)

    def is_muted(self) -> bool:
        with self._lock:
            return self._is_muted

    def toggle_muted(self) -> bool:
        with self._lock:
            self._is_muted = not self._is_muted
            return self._is_muted

    def stop(self) -> None:
        """Dừng luồng âm thanh khi thoát ứng dụng"""
        self._running = False

    def _worker_loop(self) -> None:
        while self._running:
            with self._lock:
                muted = self._is_muted
                sev = self._current_severity

            if muted or sev != AlertSeverity.DANGER:
                time.sleep(0.05)
                continue

            # Chỉ phát còi liên tục khi đạt mức ĐỎ (Nguy cơ va chạm)
            self._play_beep(freq=1600, duration_ms=150)
            self._sleep_interruptible(0.25)

    def _sleep_interruptible(self, duration_sec: float) -> None:
        steps = int(duration_sec / 0.05)
        for _ in range(steps):
            if not self._running:
                break
            time.sleep(0.05)

    def _play_beep(self, freq: int, duration_ms: int) -> None:
        if HAS_WINSOUND:
            key = (int(freq), int(duration_ms))
            wav_bytes = self._wav_cache.get(key)
            if wav_bytes is None:
                wav_bytes = build_beep_wav_bytes(freq=key[0], duration_ms=key[1])
                self._wav_cache[key] = wav_bytes
            try:
                winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
                return
            except Exception:
                pass
            try:
                winsound.Beep(freq, duration_ms)
                return
            except Exception:
                pass

        try:
            if sys.stdout is not None:
                sys.stdout.write('\a')
                sys.stdout.flush()
        except Exception:
            pass
