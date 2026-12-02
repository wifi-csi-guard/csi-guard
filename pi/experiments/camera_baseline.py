"""Camera baseline: the same session filmed with a phone, falls detected from body pose.

A standard vision fall rule on MediaPipe Pose: the torso centre drops by `DROP` (fraction of the
frame height) within `WITHIN_S`, and the torso then stays near horizontal (> `LYING_DEG` from
vertical) for `HOLD_S`. When the camera can't see the person (dark, occluded, another room) no
pose is found and nothing can be detected — which is the point of the comparison.

Sync: start the phone recording first, then press 수집 시작 in view of the camera. `--offset` is
the video time (s) at which the session started (find it once by eye in the video).

    python -m pi.experiments.camera_baseline video.mp4 --session "G:/.../sessions/S109" --offset 3.2
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import urllib.request
from pathlib import Path

import numpy as np

from pi.experiments import score

MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/pose_landmarker/"
             "pose_landmarker_lite/float16/latest/pose_landmarker_lite.task")
MODEL_PATH = Path("data/models/pose_landmarker_lite.task")
DROP = 0.15  # torso centre falls this much of the frame height ...
WITHIN_S = 1.0  # ... within this time
LYING_DEG = 60.0  # then the shoulder-hip line is this far from vertical ...
HOLD_S = 1.0  # ... for this long
SKIP_S = 5.0  # one detection per fall
STEP = 2  # analyse every 2nd frame (15 fps from 30)


def ensure_model(path: Path = MODEL_PATH) -> Path:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(MODEL_URL, path)
    return path


def pose_track(video: str | Path, step: int = STEP):
    """Per analysed frame: time (s), torso centre y (0 top .. 1 bottom), torso angle from vertical (deg).
    NaN where no person is found."""
    import cv2
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    opts = vision.PoseLandmarkerOptions(base_options=BaseOptions(model_asset_path=str(ensure_model())),
                                        running_mode=vision.RunningMode.VIDEO, num_poses=1)
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    t_out, cy, ang = [], [], []
    with vision.PoseLandmarker.create_from_options(opts) as lm:
        k = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if k % step == 0:
                h, w = frame.shape[:2]
                t = k / fps
                img = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                res = lm.detect_for_video(img, int(t * 1000))
                if res.pose_landmarks:
                    p = res.pose_landmarks[0]
                    sx, sy = (p[11].x + p[12].x) / 2, (p[11].y + p[12].y) / 2  # shoulders
                    hx, hy = (p[23].x + p[24].x) / 2, (p[23].y + p[24].y) / 2  # hips
                    cy.append((sy + hy) / 2)
                    ang.append(math.degrees(math.atan2(abs(sx - hx) * w, abs(sy - hy) * h + 1e-9)))
                else:
                    cy.append(np.nan)
                    ang.append(np.nan)
                t_out.append(t)
            k += 1
    cap.release()
    return np.array(t_out), np.array(cy), np.array(ang)


def detect_falls(t: np.ndarray, cy: np.ndarray, ang: np.ndarray) -> list[float]:
    """Times (video s) where the torso drops fast and then stays near horizontal."""
    out, last = [], -1e9
    for i in range(len(t)):
        if not np.isfinite(cy[i]) or t[i] - last < SKIP_S:
            continue
        win = (t > t[i]) & (t <= t[i] + WITHIN_S) & np.isfinite(cy)
        if not win.any():
            continue
        j = np.flatnonzero(win)[np.argmax(cy[win])]
        if cy[j] - cy[i] < DROP:
            continue
        hold = (t >= t[j]) & (t <= t[j] + HOLD_S) & np.isfinite(ang)
        if hold.sum() >= 3 and np.median(ang[hold]) >= LYING_DEG:
            out.append(float(t[i]))
            last = t[i]
    return out


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Camera (pose) fall baseline for one filmed session")
    ap.add_argument("video")
    ap.add_argument("--session", required=True, help="session folder (labels.csv, meta.json)")
    ap.add_argument("--offset", type=float, required=True, help="video time (s) when the session started")
    ap.add_argument("--out", default="data/processed/experiments/camera.jsonl", help="appends one result line")
    args = ap.parse_args()

    from pi.collect.session import read_labels
    sess = Path(args.session)
    meta = json.loads((sess / "meta.json").read_text(encoding="utf-8"))
    falls = [(a, b) for a, b, lab in read_labels(sess / "labels.csv") if lab == "fall"]
    t, cy, ang = pose_track(args.video)
    found = [x - args.offset for x in detect_falls(t, cy, ang)]
    hit, fa = score(found, falls)
    seen = float(np.mean(np.isfinite(cy))) if len(cy) else 0.0
    res = {"session": meta.get("session_id", sess.name), "condition": meta.get("condition", "base"),
           "falls": len(falls), "camera_detected": hit, "camera_false_alarms": fa, "person_visible": round(seen, 3),
           "detections_s": [round(x, 1) for x in found]}
    print(json.dumps(res, ensure_ascii=False))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "a", encoding="utf-8") as f:
        f.write(json.dumps(res, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
