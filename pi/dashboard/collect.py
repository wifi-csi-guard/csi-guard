"""Record collection sessions from the dashboard (start / label / stop over HTTP).

Wraps `pi.collect.record.Recorder` unchanged, so a session saved here is the same
folder (packets.bin, labels.csv, meta.json) as one from `python -m pi.collect.record`
and loads with `pi.collect.session.load_session`.

Threads: the detector thread feeds packets, HTTP threads start / label / stop, and
a ticker thread advances the timed plan every 0.1 s (so plan steps don't wait for
the 1 s decision loop). One lock serializes them.
"""
from __future__ import annotations

import datetime as dt
import re
import threading
import time
from pathlib import Path
from typing import Callable

from pi.collect.record import KEYS, Recorder, parse_plan
from pi.config import LABELS

# Conditions a camera cannot handle, recorded per session so evaluation can split by them (data/PROTOCOL.md)
CONDITIONS = ("base", "dark", "obstacle", "wall")
_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")  # becomes a folder name: no path separators
_NUMBERED = re.compile(r"^S(\d{3})$")
_KEY_OF = {lab: k for k, lab in KEYS.items() if k != " "}  # label -> Recorder key ("fall" -> "4", None -> "0")
_STATUS_LINE = re.compile(r"^\s*\d+\.\d+s  \[")  # Recorder's once-a-second status line


class CollectError(Exception):
    """A request the controller refuses; `status` is the HTTP code to answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class CollectController:
    def __init__(self, root: str | Path, sessions_csv: str | Path | None,
                 clock: Callable[[], float] = time.monotonic,
                 on_event: Callable[[str], None] | None = None, keep_recent: int = 10,
                 synced: bool = False):
        self.root = Path(root)
        self.synced = synced  # root is inside the Drive team folder, so saved sessions are shared automatically
        self.sessions_csv = Path(sessions_csv) if sessions_csv else None
        self.clock = clock
        self.on_event = on_event
        self._lock = threading.Lock()
        self._rec: Recorder | None = None
        self._info: dict = {}
        self._prompt = ""
        self._recent: list[dict] = []
        self._keep = keep_recent

    # --- requests (HTTP threads) ---
    def start(self, form: dict) -> dict:
        session = str(form.get("session", "")).strip()
        subject = str(form.get("subject", "")).strip()
        condition = str(form.get("condition") or "base").strip()
        plan_text = str(form.get("plan", "")).strip()
        if not _SESSION_ID.match(session):
            raise CollectError(400, "세션 ID는 영문 · 숫자 · - · _ 32자 이내 (예: S101)")
        if not subject or len(subject) > 32:
            raise CollectError(400, "수행자를 입력하세요 (32자 이내)")
        if condition not in CONDITIONS:
            raise CollectError(400, f"조건은 {', '.join(CONDITIONS)} 중 하나")
        try:
            plan = parse_plan(plan_text) if plan_text else None
        except ValueError as e:
            raise CollectError(400, f"계획 오류: {e}") from None
        note = str(form.get("note", "")).strip()[:200]
        meta = {
            "session_id": session, "date": dt.date.today().isoformat(), "subject": subject,
            "layout": str(form.get("layout", "")).strip()[:32], "band": str(form.get("band", "")).strip()[:16],
            # sessions.csv keeps its columns, so the condition also goes in front of the note
            "note": f"[{condition}] {note}".strip(), "plan": plan_text, "condition": condition,
            "source": "dashboard",
        }
        with self._lock:
            if self._rec is not None:
                raise CollectError(409, f"이미 {self._info['session']} 수집 중")
            try:
                rec = Recorder(self.root / session, meta, plan, say=self._say)
            except FileExistsError:
                raise CollectError(409, f"{session} 폴더가 이미 있습니다. 다른 세션 ID를 쓰세요") from None
            self._prompt = ""
            rec.start(self.clock())
            self._rec = rec
            self._info = {"session": session, "subject": subject, "condition": condition}
        self._emit(f"수집 시작: {session} ({subject}, {condition})")
        return {"session": session}

    def set_label(self, label: str | None) -> None:
        if label is not None and label not in LABELS:
            raise CollectError(400, f"라벨은 {', '.join(LABELS)} 또는 null")
        with self._lock:
            if self._rec is None:
                raise CollectError(409, "수집 중이 아닙니다")
            self._rec.key(_KEY_OF[label], self.clock())

    def stop(self) -> dict:
        with self._lock:
            if self._rec is None:
                raise CollectError(409, "수집 중이 아닙니다")
            rec, self._rec = self._rec, None
            meta = rec.finish(self.clock(), self.sessions_csv)
            saved = {"session": meta["session_id"], "path": str(rec.out_dir), "duration_s": meta["duration_s"],
                     "packets": meta["packets"], "receivers": meta["receivers"], "labels": meta["labels"],
                     "condition": meta.get("condition")}
            self._recent = ([saved] + self._recent)[: self._keep]
            self._prompt = ""
        self._emit(f"수집 저장: {saved['session']} ({saved['duration_s']}초, 패킷 {saved['packets']}개)")
        return saved

    # --- inputs (detector and ticker threads) ---
    def on_packet(self, data: bytes, now: float) -> None:
        if self._rec is None:  # cheap check without the lock; re-checked inside
            return
        with self._lock:
            if self._rec is not None:
                self._rec.handle(data, now)

    def tick(self) -> None:
        with self._lock:
            if self._rec is not None:
                self._rec.tick(self.clock())

    def start_ticker(self, period_s: float = 0.1) -> threading.Thread:
        def loop():
            while True:
                self.tick()
                time.sleep(period_s)

        th = threading.Thread(target=loop, daemon=True)
        th.start()
        return th

    def close(self) -> dict | None:
        """Save a running session (dashboard shutting down)."""
        try:
            return self.stop()
        except CollectError:
            return None

    # --- output (HTTP thread) ---
    def snapshot(self) -> dict:
        with self._lock:
            out = {"recording": self._rec is not None, "conditions": list(CONDITIONS), "recent": list(self._recent),
                   "root": str(self.root), "synced": self.synced}
            if self._rec is None:
                out["next_session"] = self.next_session_id()
                return out
            rec, now = self._rec, self.clock()
            t = rec.rel(now)
            out.update(self._info, elapsed_s=round(t, 1), label=rec.labels.current, prompt=self._prompt,
                       packets=rec.packets, plan=self._plan_progress(rec.plan, t),
                       receivers=[{"rx_id": rx, "frames": st.csi_count, "lost": st.lost_count,
                                   "connected": st.connected} for rx, st in sorted(rec.core.receivers.items())])
            return out

    def next_session_id(self) -> str:
        nums = [int(m.group(1)) for p in self.root.glob("S*") if p.is_dir() and (m := _NUMBERED.match(p.name))]
        return f"S{max(nums) + 1:03d}" if nums else "S101"

    # --- helpers ---
    @staticmethod
    def _plan_progress(plan, t: float) -> dict | None:
        """Which timed step is running, from the plan and elapsed time (Recorder advances the same way)."""
        if not plan:
            return None
        items = [{"label": s.label, "seconds": s.seconds} for s in plan]  # the page turns these into instructions
        total = sum(s.seconds for s in plan)
        end = 0.0
        for i, step in enumerate(plan):
            end += step.seconds
            if t < end:
                nxt = plan[i + 1].label if i + 1 < len(plan) else "end"
                return {"step": i + 1, "steps": len(plan), "label": step.label, "left_s": round(end - t, 1),
                        "in_step_s": round(t - (end - step.seconds), 1), "next": nxt, "items": items,
                        "total_s": total}
        return {"step": len(plan), "steps": len(plan), "label": None, "left_s": 0.0, "in_step_s": 0.0,
                "next": "end", "done": True, "items": items, "total_s": total}

    def _say(self, text: str) -> None:  # called by Recorder with the lock held
        if _STATUS_LINE.match(text):
            return  # the dashboard shows its own receiver stats
        text = text.replace("q로 저장", "저장 버튼을 누르세요").strip()
        self._prompt = text
        if "다음:" not in text:  # countdowns only go to the screen, not the event log
            self._emit(text)

    def _emit(self, text: str) -> None:
        if self.on_event:
            self.on_event(text)
