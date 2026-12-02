import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pi.dashboard.notify import NtfyNotifier
from pi.dashboard.state import DashboardState
from pi.detector.live import Decision


def fake_ntfy():
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
            got.append((self.path, dict(self.headers), body))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, got


def test_fall_alert_reaches_ntfy_and_guardian_answer_is_recorded(tmp_path):
    srv, got = fake_ntfy()
    try:
        n = NtfyNotifier(tmp_path / "notify.json", server=f"http://127.0.0.1:{srv.server_address[1]}")
        n(dict(wall="2026-12-02 10:00:00", confidence=0.9))  # no topic yet: nothing sent, no error
        assert got == []
        n.configure(n.new_topic())
        assert n.topic.startswith("csi-guard-") and NtfyNotifier(tmp_path / "notify.json").topic == n.topic

        records = tmp_path / "detections.jsonl"
        state = DashboardState(notifiers=[n], clock=lambda: 100.0, records_path=str(records))
        state.on_decision(Decision(100.0, {}, {"fall_event": 0.92}, "fall", "fall", True))
        path, headers, body = got[0]
        assert path == f"/{n.topic}" and headers["Priority"] == "urgent"
        title = headers["Title"]  # RFC 2047, so Korean survives latin-1 headers
        assert base64.b64decode(title[len("=?UTF-8?B?"):-2]).decode("utf-8") == "낙상 감지"
        assert "낙상이 감지되었습니다" in body and "%" not in body  # time only, no confidence

        snap = state.snapshot()
        assert snap["alert"]["confidence"] == 0.92 and snap["alert"]["notified"]
        state.acknowledge("false_alarm")
        snap = state.snapshot()
        assert snap["alert"] is None and snap["detections"][0]["action"] == "false_alarm"
        state.acknowledge("confirmed", alert_id=1)  # corrected later from the history
        lines = [json.loads(x) for x in records.read_text(encoding="utf-8").splitlines()]
        assert [x["action"] for x in lines] == ["false_alarm", "confirmed"] and lines[-1]["confidence"] == 0.92
    finally:
        srv.shutdown()
