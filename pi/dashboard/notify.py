"""Guardian phone alerts through ntfy (https://ntfy.sh): one HTTP POST per fall, the guardian's ntfy app
subscribed to the same topic shows an urgent push. No sign-up; the topic name is the secret, so it
gets a random suffix. Only text is sent (time, confidence), never signal data.
"""
from __future__ import annotations

import base64
import json
import secrets
import time
import urllib.request
from pathlib import Path

DEFAULT_SERVER = "https://ntfy.sh"


class NtfyNotifier:
    def __init__(self, config_path: str | Path = "data/processed/notify.json", server: str = DEFAULT_SERVER,
                 retries: int = 3, timeout_s: float = 5.0):
        self.path = Path(config_path)
        self.server, self.retries, self.timeout_s = server, retries, timeout_s
        self.topic: str | None = None
        self.dashboard_url: str | None = None
        self.last_error: str | None = None
        if self.path.exists():
            cfg = json.loads(self.path.read_text(encoding="utf-8"))
            self.topic, self.server = cfg.get("topic"), cfg.get("server", server)
            self.dashboard_url = cfg.get("dashboard_url")

    @staticmethod
    def new_topic() -> str:
        return "csi-guard-" + secrets.token_hex(6)  # unguessable: anyone who knows the name can subscribe

    def configure(self, topic: str | None, dashboard_url: str | None = None) -> None:
        self.topic = (topic or "").strip() or None
        self.dashboard_url = dashboard_url or self.dashboard_url
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"topic": self.topic, "server": self.server,
                                         "dashboard_url": self.dashboard_url}, ensure_ascii=False), encoding="utf-8")

    def info(self) -> dict:
        return {"topic": self.topic, "server": self.server,
                "subscribe_url": f"{self.server}/{self.topic}" if self.topic else None, "last_error": self.last_error}

    def send(self, title: str, message: str, priority: str = "urgent", tags: str = "rotating_light") -> bool:
        if not self.topic:
            return False
        # HTTP headers are latin-1: a Korean title goes RFC 2047 encoded, which ntfy decodes
        headers = {"Title": "=?UTF-8?B?" + base64.b64encode(title.encode("utf-8")).decode() + "?=",
                   "Priority": priority, "Tags": tags}
        if self.dashboard_url:
            headers["Click"] = self.dashboard_url
        for k in range(self.retries):
            try:
                req = urllib.request.Request(f"{self.server}/{self.topic}", data=message.encode("utf-8"),
                                             headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                    if 200 <= r.status < 300:
                        self.last_error = None
                        return True
            except Exception as e:  # no internet, server down: retry, then report on the dashboard
                self.last_error = f"{type(e).__name__}: {e}"
            time.sleep(0.5 * (k + 1))
        return False

    def __call__(self, event: dict) -> None:
        """AlertManager notifier: an urgent push for a fall (nothing to do until a topic is set)."""
        if not self.topic:
            return
        conf = event.get("confidence")
        msg = f"{event.get('wall', '')} 낙상이 감지되었습니다" + (f" (신뢰도 {conf:.0%})" if conf is not None else "")
        if not self.send("낙상 감지", msg):
            raise RuntimeError(f"ntfy send failed: {self.last_error}")
