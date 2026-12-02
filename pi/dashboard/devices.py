"""Receivers on the device settings screen: register (name, room), empty-room calibration, presence.

Receivers find the dashboard by themselves over Wi-Fi (UDP + HELLO), so "adding" one only names a
receiver that is already sending, and starts a CALIBRATION_S empty-room measurement right away.

Calibration measures each receiver's quiet motion level: the same motion index as the fall detector
(pi.models.feature.fall_event: spread of the per-packet-normalized CSI over 0.5 s), one median per
second, then the 10th percentile, also like the detector. It
- seeds the fall detector's baseline (`on_calibrated`), so detection starts from a level measured in
  an empty room instead of the first 30 s after start-up
- sets the presence threshold: motion above ON_RATIO x baseline on any receiver = someone moving.

Presence: someone moved within `presence_timeout_s` -> present, else absent. A fall keeps "present"
(a person lying still after a fall must not read as having left).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np

from pi.models.feature import fall_event as fe

CALIBRATION_S = 60.0
REQUIRED = 3  # the fall detector uses receivers 1-3: calibrate the empty room only with all of them
PRESENCE_TIMEOUT_S = 60.0
MAX_TEXT = 20


class DeviceError(ValueError):
    pass


class Devices:
    def __init__(self, path: str | Path | None = "data/processed/devices.json",
                 on_calibrated: Callable[[int, float], None] | None = None,
                 on_event: Callable[[str], None] | None = None,
                 calibration_s: float = CALIBRATION_S, presence_timeout_s: float = PRESENCE_TIMEOUT_S,
                 required: int = REQUIRED):
        self.path = Path(path) if path else None
        self.on_calibrated, self.on_event = on_calibrated, on_event
        self.calibration_s, self.presence_timeout_s, self.required = calibration_s, presence_timeout_s, required
        self.devices: dict[int, dict] = {}  # rx_id -> {name, room, calibration}
        if self.path and self.path.exists():
            self.devices = {int(k): v for k, v in json.loads(self.path.read_text(encoding="utf-8")).items()}
        self._cal: dict[int, dict] = {}  # running calibrations: rx_id -> {start, levels, rssi, noise}
        self.level: dict[int, float] = {}  # latest motion level per receiver
        self.last_active: float | None = None
        self.ticks = self.skips = 0
        self._lock = threading.Lock()

    # --- HTTP thread ---
    def add(self, rx_id, name, room, now: float) -> None:
        """Register (name, room). Calibration is separate: it needs every receiver connected."""
        rx_id = _rx(rx_id)
        name, room = _text(name, "이름"), _text(room, "공간")
        with self._lock:
            self.devices[rx_id] = {"name": name, "room": room, "calibration": None}
            self._save()
        self._say(f"장치 등록: rx{rx_id} {name} ({room})")

    def remove(self, rx_id) -> None:
        rx_id = _rx(rx_id)
        with self._lock:
            if self.devices.pop(rx_id, None) is None:
                raise DeviceError("등록되지 않은 장치입니다")
            self._cal.pop(rx_id, None)
            self._save()
        self._say(f"장치 삭제: rx{rx_id}")

    def calibrate(self, rx_id, now: float, core=None) -> None:
        """One registered receiver, or every registered one when rx_id is None (the whole room is empty).
        Only with `required` receivers registered and all of them connected (core given)."""
        with self._lock:
            ids = list(self.devices) if rx_id is None else [_rx(rx_id)]
            if not ids or any(i not in self.devices for i in ids):
                raise DeviceError("등록된 장치가 없습니다" if not ids else "먼저 장치를 추가하세요")
            if core is not None:
                on = sum(1 for i in self.devices if (st := core.receivers.get(i)) and st.connected)
                if len(self.devices) < self.required or on < len(self.devices):
                    raise DeviceError(f"수신기 {self.required}대가 모두 연결돼야 캘리브레이션할 수 있습니다 "
                                      f"(현재 {on}/{max(self.required, len(self.devices))})")
            for i in ids:
                self._start(i, now)
        self._say(f"빈 방 캘리브레이션 시작: {', '.join(f'rx{i}' for i in ids)} ({self.calibration_s:.0f}초)")

    # --- detector thread, once per decision ---
    def tick(self, core, now: float, fall: bool = False) -> None:
        self.ticks += 1
        done = []
        with self._lock:
            got = False
            for rx_id, st in list(core.receivers.items()) if core else []:
                lv = self._measure(st, now) if st.connected else None
                if lv is None:
                    continue
                got = True
                level, rssi, noise = lv
                self.level[rx_id] = level
                cal = self._cal.get(rx_id)
                if cal is not None:
                    cal["levels"].append(level); cal["rssi"].append(rssi); cal["noise"].append(noise)
                c = (self.devices.get(rx_id) or {}).get("calibration")
                if c and rx_id not in self._cal and level > c["threshold"]:
                    self.last_active = now
            for rx_id, cal in list(self._cal.items()):  # ends on time even if the receiver went quiet
                if now - cal["start"] >= self.calibration_s:
                    done.append((rx_id, self._finish(rx_id)))
            if not got:
                self.skips += 1
            if fall:
                self.last_active = now
        for rx_id, c in done:
            if c is None:
                self._say(f"rx{rx_id} 캘리브레이션 실패: 측정된 신호가 부족합니다. 다시 측정하세요")
                continue
            if self.on_calibrated:
                self.on_calibrated(rx_id, c["motion_base"])
            self._say(f"rx{rx_id} 캘리브레이션 완료: 기준 {c['motion_base']:.3f}, 임계 {c['threshold']:.3f}"
                      + (" · 측정 중 움직임 감지, 방을 비우고 다시 측정하세요" if c["moved"] else ""))

    # --- HTTP thread ---
    def snapshot(self, core, now: float, state: str | None) -> dict:
        with self._lock:
            ids = sorted(set(self.devices) | set(core.receivers if core else ()))
            out = []
            for rx_id in ids:
                dev = self.devices.get(rx_id)
                st = core.receivers.get(rx_id) if core else None
                last = st.frames[-1] if st and st.frames else None
                cal = self._cal.get(rx_id)
                status = ("new" if dev is None else "calibrating" if cal else
                          "online" if st and st.connected else "offline")
                out.append({
                    "rx_id": rx_id, "registered": dev is not None, "status": status,
                    "name": dev["name"] if dev else None, "room": dev["room"] if dev else None,
                    "addr": getattr(st, "addr", None),
                    "channel": last.channel if last else None, "bandwidth": last.bandwidth_mhz if last else None,
                    "n_sub": last.n_sub if last else None,
                    "rssi": round(float(last.rssi)) if last else None,
                    "noise": last.meta.get("noise_floor") if last else None,
                    "level": None if rx_id not in self.level else round(self.level[rx_id], 4),
                    "calibration": dev["calibration"] if dev else None,
                    "cal_left_s": max(0.0, round(self.calibration_s - (now - cal["start"]), 1)) if cal else None,
                    "cal_total_s": self.calibration_s,
                    "uptime_s": st.last_heartbeat.uptime_s if st and st.last_heartbeat else None,
                })
            return {"devices": out, "presence": self._presence(now, state), "ticks": self.ticks, "skips": self.skips,
                    "presence_timeout_s": self.presence_timeout_s}

    # --- helpers (lock held) ---
    def _presence(self, now: float, state: str | None) -> dict:
        if not any(d.get("calibration") for d in self.devices.values()):
            return {"state": "waiting", "since_motion_s": None}  # nothing calibrated: no threshold yet
        ago = None if self.last_active is None else round(now - self.last_active, 1)
        present = state == "fall" or (ago is not None and ago < self.presence_timeout_s)
        return {"state": "present" if present else "absent", "since_motion_s": ago}

    def _start(self, rx_id: int, now: float) -> None:
        self._cal[rx_id] = {"start": now, "levels": [], "rssi": [], "noise": []}

    def _finish(self, rx_id: int) -> dict | None:
        cal = self._cal.pop(rx_id)
        lv = np.array(cal["levels"])
        if len(lv) < max(3, self.calibration_s / 4):  # receiver was away for most of it
            return None
        base = round(float(np.percentile(lv, 10)), 5)
        c = {"motion_base": base, "threshold": round(base * fe.ON_RATIO, 5),
             "base_rssi": round(float(np.mean(cal["rssi"])), 1),
             "noise_floor": round(float(np.median(cal["noise"])), 1),
             "moved": bool(np.percentile(lv, 90) > base * fe.ON_RATIO),
             "at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": self.calibration_s}
        if rx_id in self.devices:
            self.devices[rx_id]["calibration"] = c
            self._save()
        return c

    @staticmethod
    def _measure(st, now: float) -> tuple[float, float, float] | None:
        """(motion level over the last second, mean RSSI, median noise floor) from the recent frames."""
        frames = [f for f in list(st.frames) if now - f.meta["host_t"] <= 1.5]
        if len(frames) < 20:
            return None
        n_sub = frames[-1].n_sub
        frames = [f for f in frames if f.n_sub == n_sub]
        t = np.array([f.meta["host_t"] for f in frames])
        _, m = fe.motion_series(t, np.stack([f.csi for f in frames]), now - 1.0, now)
        if not np.isfinite(m).any():
            return None
        return (float(np.nanmedian(m)), float(np.mean([f.rssi for f in frames])),
                float(np.median([f.meta.get("noise_floor", 0) for f in frames])))

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({str(k): v for k, v in self.devices.items()}, ensure_ascii=False, indent=1),
                                 encoding="utf-8")

    def _say(self, text: str) -> None:
        if self.on_event:
            self.on_event(text)


def _rx(v) -> int:
    try:
        rx = int(v)
    except (TypeError, ValueError):
        raise DeviceError("수신기 번호가 필요합니다") from None
    if not 1 <= rx <= 255:
        raise DeviceError("수신기 번호는 1~255입니다")
    return rx


def _text(v, what: str) -> str:
    s = str(v or "").strip()
    if not s or len(s) > MAX_TEXT:
        raise DeviceError(f"{what}은(는) 1~{MAX_TEXT}자로 입력하세요")
    return s
