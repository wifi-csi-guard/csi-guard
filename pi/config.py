"""Tunable numbers for the Pi pipeline.

Keep values that depend on the hardware or the dataset here, not in code,
so switching from WiFall to ESP32-C5 data only needs a config change.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ResampleConfig:
    rate_hz: float = 100.0  # output rate after resampling
    max_gap_s: float = 0.2  # gaps longer than this become NaN instead of being interpolated


DEFAULT_RESAMPLE = ResampleConfig()


@dataclass(frozen=True)
class IngestConfig:
    port: int = 5005  # UDP port, see protocol/SPEC.md
    disconnect_timeout_s: float = 10.0  # no message for this long -> receiver marked disconnected
    buffer_s: float = 30.0  # how much recent data to keep per receiver
    hello_interval_s: float = 1.0  # HELLO broadcast period so receivers find the Pi (SPEC v1.2); 0 = off


DEFAULT_INGEST = IngestConfig()


# Our 4 states, in report order. WiFall has no "empty".
LABELS = ("empty", "moving", "still", "fall")


@dataclass(frozen=True)
class WindowConfig:
    length_s: float = 2.0  # one decision looks at this much data (draft, to be decided together)
    overlap: float = 0.5  # fraction shared with the next window
    max_gap_fraction: float = 0.1  # drop windows with more missing rows than this
    min_label_coverage: float = 0.5  # a window gets a label only if one label covers this much of it


DEFAULT_WINDOW = WindowConfig()


@dataclass(frozen=True)
class EvalTargets:
    """Deck targets checked by the evaluation report (Notion main 3.2)."""
    accuracy: float = 0.90
    fall_recall: float = 0.80
    false_alarm_rate: float = 0.20  # non-fall windows predicted as fall


DEFAULT_TARGETS = EvalTargets()


@dataclass(frozen=True)
class DetectorConfig:
    hop_s: float = 1.0  # one live decision per this many seconds
    confirm: int = 2  # same label this many decisions in a row before the shown state changes
    # fall: confirmed once it wins confirm_fall of the last fall_window decisions (2 of 3, the same final
    # rule as the Valeo in-cabin radar SVM): one stray window no longer raises an alert, still within ~3 s
    confirm_fall: int = 2
    fall_window: int = 3


DEFAULT_DETECTOR = DetectorConfig()


@dataclass(frozen=True)
class DashboardConfig:
    http_port: int = 8000
    history_s: float = 300.0  # how much decision history the page shows
    max_events: int = 200  # state changes, connects, alerts kept for the event log
    alert_cooldown_s: float = 60.0  # no second fall alert within this time (re-alert suppression)


DEFAULT_DASHBOARD = DashboardConfig()
