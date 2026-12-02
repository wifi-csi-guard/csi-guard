"""Web dashboard: live detector + a small HTTP server (stdlib only, runs on the Pi).

Run: python -m pi.dashboard   (falls from data/models/fall_event.pkl if trained: then only fall vs
everyday life; --model adds a window model for empty / moving / still)
Then open http://<pi or pc ip>:8000 on any device on the same network.

GET  /                    the page (static/index.html)
GET  /api/state           current snapshot as JSON (the page polls this every second)
GET  /api/guide           docs/SETUP.md (the 설치 가이드 screen renders it)
GET  /api/csi             recent amplitude per receiver, downsampled (?seconds=2..30, ?img=0 for motion only)
POST /api/ack             {action: "confirmed" | "false_alarm" | null, id?} guardian's answer to a fall alert
GET  /api/notify          guardian phone alert settings (ntfy topic)
POST /api/notify          {topic} or {new: true} -> set / generate the topic; POST /api/notify/test sends a test push
POST /api/collect/start   {session, subject, layout, band, condition, note, plan} -> start recording
POST /api/collect/label   {label: "empty" | "moving" | "still" | "fall" | null}
POST /api/collect/stop    save the session (same files as `python -m pi.collect.record`)
POST /api/devices/add       {rx_id, name, room} -> register a receiver and start its empty-room calibration
POST /api/devices/calibrate {rx_id | null} -> calibrate one receiver, or all registered ones
POST /api/devices/remove    {rx_id}
POST /api/ble/scan          find receivers waiting for Wi-Fi setup over Bluetooth (PROV_CARE_*)
POST /api/ble/setup         {addresses, ssid, password} -> send the Wi-Fi to them (pi.dashboard.ble_setup)
POST /api/learn             retrain now on every session + guardian feedback (pi.models.feature.learn)
POST /api/learn/auto        {on: bool} retrain automatically after each saved session / guardian answer
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pi.config import DEFAULT_DASHBOARD, DEFAULT_DETECTOR, DEFAULT_INGEST, DashboardConfig, IngestConfig
from pi.dashboard import csi_preview
from pi.dashboard.collect import CollectController, CollectError
from pi.dashboard.devices import DeviceError, Devices
from pi.dashboard.state import DashboardState
from pi.detector import live

STATIC = Path(__file__).parent / "static"
GUIDE = Path(__file__).resolve().parents[2] / "docs" / "SETUP.md"  # the 설치 가이드 screen shows this file
MAX_BODY = 16 * 1024


def make_handler(state: DashboardState, collect: CollectController | None = None, notifier=None):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise CollectError(413, "요청이 너무 큽니다")
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                raise CollectError(400, "JSON이 아닙니다") from None
            if not isinstance(data, dict):
                raise CollectError(400, "JSON 객체가 필요합니다")
            return data

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path  # other query parameters are ignored (cache busters, phone browsers)
            if path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/state":
                snap = state.snapshot()
                if collect:
                    snap["collect"] = collect.snapshot()
                if state.learner:
                    snap["learn"] = state.learner.snapshot()
                if state.ble:
                    snap["ble"] = state.ble.snapshot() | {"ssid": state.ble.ssid}
                self._json(200, snap)
            elif path == "/api/guide":
                self._send(200, GUIDE.read_bytes() if GUIDE.exists() else "# 가이드 없음".encode(),
                           "text/markdown; charset=utf-8")
            elif path == "/api/notify":
                self._json(200, notifier.info() if notifier else {"topic": None})
            elif path == "/api/csi":
                # ?seconds=2..30 (default 10), ?img=0 -> motion index only (status tab)
                q = parse_qs(url.query)
                try:
                    seconds = min(max(float(q.get("seconds", ["10"])[0]), 2.0), 30.0)
                except ValueError:
                    seconds = 10.0
                with_img = q.get("img", ["1"])[0] != "0"
                self._json(200, csi_preview.preview(state.core, time.monotonic(), seconds=seconds, with_img=with_img)
                           if state.core else {"rx": {}})
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            path = urlsplit(self.path).path
            if path == "/api/ack":
                try:
                    body = self._body()
                except CollectError as e:
                    self._json(e.status, {"error": str(e)})
                    return
                action = body.get("action")
                if action not in (None, "confirmed", "false_alarm"):
                    self._json(400, {"error": "action: confirmed | false_alarm | null"})
                    return
                state.acknowledge(action, body.get("id"))
                if action and state.learner:  # each guardian answer is a labeled example of this home
                    state.learner.trigger("보호자 피드백")
                self._send(200, b"{}", "application/json")
            elif notifier and path in ("/api/notify", "/api/notify/test"):
                try:
                    body = self._body()
                except CollectError as e:
                    self._json(e.status, {"error": str(e)})
                    return
                if path == "/api/notify":
                    topic = notifier.new_topic() if body.get("new") else str(body.get("topic", ""))[:64]
                    notifier.configure(topic, body.get("dashboard_url"))
                    state.add_event(f"보호자 알림 토픽 설정: {notifier.topic or '없음'}", kind="notify")
                    self._json(200, notifier.info())
                else:
                    ok = notifier.send("테스트 알림", "WiFi Care 보호자 알림이 연결되었습니다", priority="default", tags="white_check_mark")
                    state.add_event("테스트 알림 " + ("전송" if ok else f"실패: {notifier.last_error}"), kind="notify")
                    self._json(200 if ok else 502, dict(notifier.info(), sent=ok))
            elif state.devices and path in ("/api/devices/add", "/api/devices/calibrate", "/api/devices/remove"):
                try:
                    body, dev, now = self._body(), state.devices, state.clock()
                    if path == "/api/devices/add":
                        dev.add(body.get("rx_id"), body.get("name"), body.get("room"), now)
                    elif path == "/api/devices/calibrate":
                        dev.calibrate(body.get("rx_id"), now, state.core)
                    else:
                        dev.remove(body.get("rx_id"))
                    self._json(200, {})
                except (CollectError, DeviceError) as e:
                    self._json(getattr(e, "status", 400), {"error": str(e)})
            elif path in ("/api/ble/scan", "/api/ble/setup"):
                if not state.ble:
                    self._json(503, {"error": "블루투스 기능이 없습니다: pip install -e \".[ble]\""})
                    return
                try:
                    body = self._body()
                except CollectError as e:
                    self._json(e.status, {"error": str(e)})
                    return
                if path == "/api/ble/scan":
                    ok = state.ble.scan()
                else:
                    ssid, password = str(body.get("ssid", "")).strip(), str(body.get("password", ""))
                    addresses = [str(a) for a in body.get("addresses") or []][:8]
                    if not 1 <= len(ssid) <= 32 or len(password) > 64 or not addresses:
                        self._json(400, {"error": "장치를 고르고, Wi-Fi 이름(1~32자)과 비밀번호(64자 이하)를 넣으세요"})
                        return

                    def done(dev, res):
                        state.add_event(f"블루투스 설정: {dev['name']} " + ("Wi-Fi 연결" if res.get("ok")
                                        else f"실패 ({res.get('error')})"), kind="device")

                    ok = state.ble.setup(addresses, ssid, password, on_done=done)  # the password stays in the job
                if not ok:
                    self._json(409, {"error": "블루투스 작업이 이미 진행 중이거나 고른 장치가 없습니다"})
                    return
                self._json(202, state.ble.snapshot())
            elif state.learner and path in ("/api/learn", "/api/learn/auto"):
                try:
                    body = self._body()
                except CollectError as e:
                    self._json(e.status, {"error": str(e)})
                    return
                if path == "/api/learn":
                    state.learner.trigger("수동 학습", manual=True)
                else:
                    state.learner.auto = bool(body.get("on"))
                self._json(200, state.learner.snapshot())
            elif collect and path.startswith("/api/collect/"):
                try:
                    if path == "/api/collect/start":
                        self._json(200, collect.start(self._body()))
                    elif path == "/api/collect/label":
                        collect.set_label(self._body().get("label"))
                        self._json(200, {})
                    elif path == "/api/collect/stop":
                        saved = collect.stop()
                        if state.learner:  # more data -> retrain (deployed only if it still meets the targets)
                            state.learner.trigger(f"새 세션 {saved.get('session', '')}")
                        self._json(200, saved)
                    else:
                        self._send(404, b"not found", "text/plain")
                except CollectError as e:
                    self._json(e.status, {"error": str(e)})
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, *args):  # keep the console for detector output
            pass

    return Handler


def start_http(state: DashboardState, port: int, host: str = "0.0.0.0",
               collect: CollectController | None = None, notifier=None) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(state, collect, notifier))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def drive_data_dir() -> Path | None:
    """The team folder synced by Google Drive for Desktop (X:/내 드라이브/csi-guard-data), if this PC has it.

    Saving sessions there shares them with no upload step. CSI_GUARD_DATA overrides the search."""
    if env := os.environ.get("CSI_GUARD_DATA"):
        return Path(env)
    if os.name != "nt":
        return None  # Pi: no Drive client; sessions stay in data/raw/sessions (copy with rclone)
    for letter in "GHIJKLMNOPQRSTUVWXYZDEF":
        for name in ("내 드라이브", "My Drive"):
            p = Path(f"{letter}:/{name}/csi-guard-data")
            if p.is_dir():
                return p
    return None


def print_alert(event: dict) -> None:
    print(f"*** ALERT: {event['text']} ***", flush=True)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Live detector with a web dashboard")
    # the SVM trained on our own sessions (pi.models.feature.svm) once it exists, else the WiFall CNN
    ap.add_argument("--model", help="window model for empty / moving / still (SVM .pkl or CNN .pt). Default: none "
                    "when the fall-event model exists (only fall vs everyday life, and no torch needed), else the CNN")
    ap.add_argument("--port", type=int, default=DEFAULT_INGEST.port, help="UDP port for receivers")
    ap.add_argument("--http", type=int, default=DEFAULT_DASHBOARD.http_port, help="dashboard port")
    ap.add_argument("--no-hello", action="store_true")
    ap.add_argument("--log", help="also write every decision to this CSV")
    drive = drive_data_dir()
    ap.add_argument("--sessions-root", default=str(drive / "sessions") if drive else "data/raw/sessions",
                    help="where collected sessions are saved (default: the Drive team folder if found)")
    ap.add_argument("--sessions-csv", default=str(drive / "sessions.csv") if drive else "data/sessions.csv")
    ap.add_argument("--fall-model", default="data/models/fall_event.pkl", help="event-level fall model, if trained")
    args = ap.parse_args()

    from pi.dashboard.notify import NtfyNotifier
    notifier = NtfyNotifier()  # topic set from the page (signal tab), kept in data/processed/notify.json
    state = DashboardState(DashboardConfig(http_port=args.http), notifiers=[print_alert, notifier],
                           records_path="data/processed/detections.jsonl")
    synced = drive is not None and Path(args.sessions_root).resolve().is_relative_to(drive.resolve())
    collect = CollectController(args.sessions_root, args.sessions_csv, on_event=state.add_event, synced=synced)
    collect.start_ticker()
    httpd = start_http(state, args.http, collect=collect, notifier=notifier)
    fall_events = None
    if Path(args.fall_model).exists():  # event-level fall detector (pi.models.feature.fall_event)
        import pickle

        from pi.models.feature.fall_event import LiveFallEvents
        with open(args.fall_model, "rb") as f:
            fall_events = LiveFallEvents(pickle.load(f))  # ponytail: pickle runs code; only our own models
    state.fall_events = fall_events
    # device settings: names, empty-room calibration (seeds the fall detector's baseline), presence
    state.devices = Devices(on_event=lambda text: state.add_event(text, kind="device"),
                            on_calibrated=fall_events.set_baseline if fall_events else None)
    try:  # receivers' Wi-Fi setup over Bluetooth (extra "ble"; the Pi and most laptops have Bluetooth)
        import bleak  # noqa: F401
        import cryptography  # noqa: F401

        from pi.dashboard.ble_setup import BleJob, current_ssid
        state.ble = BleJob()
        state.ble.ssid = current_ssid()
    except ImportError:
        print("bleak / cryptography missing: Bluetooth setup off (pip install -e .[ble])", flush=True)
    if fall_events:  # learning loop: new sessions and guardian answers retrain the fall model
        from pi.models.feature.learn import Learner

        def use_model(model):
            fall_events.model = model  # hot swap: the detector reads it on its next decision

        state.learner = Learner(args.sessions_root, on_model=use_model,
                                on_event=lambda text: state.add_event(text, kind="learn"))
    if args.model is None and not fall_events:
        args.model = "data/models/cnn_wifall.pt"
    print(f"states: {args.model or 'fall / everyday only'}, falls: {args.fall_model if fall_events else 'window model'}",
          flush=True)
    print(f"dashboard on http://0.0.0.0:{args.http}  (collection: {args.sessions_root}"
          f"{', Drive' if synced else ', local only'})", flush=True)
    ingest = IngestConfig(port=args.port, hello_interval_s=0 if args.no_hello else DEFAULT_INGEST.hello_interval_s)
    try:
        live.run(live.load_model(args.model), DEFAULT_DETECTOR, ingest, on_decision=state.on_decision,
                 on_status=state.on_status, on_start=state.attach, log_path=args.log,
                 on_packet=collect.on_packet, fall_events=fall_events)
    finally:
        saved = collect.close()  # don't lose a session that was still recording
        if saved:
            print(f"saved running session {saved['session']} -> {saved['path']}", flush=True)
        httpd.shutdown()


if __name__ == "__main__":
    main()
