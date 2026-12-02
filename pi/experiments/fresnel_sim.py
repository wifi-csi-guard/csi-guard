"""Fresnel / multipath simulation: how strongly each receiver should see a fall, a slow lie-down and walking.

Model (single bounce, free space, one receiver antenna):
    H(f, t) = e^{-j 2π f d_0 / c} / d_0  +  Σ_p  Γ · e^{-j 2π f (d_1p(t) + d_2p(t)) / c} / (d_1p(t) · d_2p(t))
d_0 is the router-receiver line of sight, d_1p / d_2p the router-body and body-receiver distances
for each body point p (head, chest, hip). A body point moving across the Fresnel zones of a link
changes the reflected path length and so |H|; inside the first Fresnel zone
r = sqrt(λ d1 d2 / (d1 + d2)) the change is largest.

The motion index is the same as on the real data (pi.models.feature.fall_event): per packet the
amplitude is divided by its mean over subcarriers, then std/mean over time, averaged over
subcarriers — so simulated and measured numbers can be ranked side by side.

Geometry (metres, x along the room, y across, z height) defaults to the L1 layout diagram;
pass --geometry geometry.json to use measured positions.

    python -m pi.experiments.fresnel_sim [--geometry g.json] [--session S108 folder]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

C = 299_792_458.0
F0, BW, N_SUB = 5.18e9, 20e6, 246  # 5 GHz HE20 (channel 36), as collected
RATE = 100.0  # samples per second, as collected
GAMMA = 0.3  # body reflection amplitude (relative; only the ranking matters)
DEFAULT = {
    "router": [0.2, 2.0, 0.8],
    "receivers": {"1": [4.2, 0.8, 1.0], "2": [4.2, 2.0, 0.4], "3": [4.2, 3.2, 1.0]},  # A, B (low), C
    "mat": [2.2, 2.0],
}


def body_points(xy, torso_z):
    """Head, chest, hip for a body whose torso centre is at height torso_z (lying when low)."""
    x, y = xy
    lying = torso_z < 0.4
    if lying:
        return np.array([[x - 0.6, y, 0.15], [x - 0.2, y, 0.15], [x + 0.2, y, 0.15]])
    return np.array([[x, y, torso_z + 0.6], [x, y, torso_z + 0.3], [x, y, torso_z]])


def trajectory(kind: str, mat) -> list[np.ndarray]:
    """Body point positions sampled at RATE for one motion."""
    mx, my = mat
    if kind == "fall":  # 0.8 s from standing to the floor, moving 0.6 m forward
        n = int(0.8 * RATE)
        return [body_points((mx - 0.6 + 0.6 * s, my), 1.0 - 0.85 * s ** 2) for s in np.linspace(0, 1, n)]
    if kind == "lie_down":  # 3 s, slowly, in place
        n = int(3.0 * RATE)
        return [body_points((mx, my), 1.0 - 0.85 * s) for s in np.linspace(0, 1, n)]
    if kind == "walk":  # 2 s across the mat at 1 m/s, torso bobbing 3 cm
        n = int(2.0 * RATE)
        return [body_points((mx - 1.0 + 2.0 * s, my + 0.3), 1.0 + 0.03 * np.sin(2 * np.pi * 2 * 2 * s))
                for s in np.linspace(0, 1, n)]
    raise ValueError(kind)


def channel(tx, rx, points, freqs) -> np.ndarray:
    tx, rx = np.asarray(tx, float), np.asarray(rx, float)
    d0 = np.linalg.norm(rx - tx)
    h = np.exp(-2j * np.pi * freqs * d0 / C) / d0
    for p in points:
        d1, d2 = np.linalg.norm(p - tx), np.linalg.norm(rx - p)
        h = h + GAMMA * np.exp(-2j * np.pi * freqs * (d1 + d2) / C) / (d1 * d2)
    return h


def motion_index(tx, rx, traj) -> float:
    freqs = F0 + np.linspace(-BW / 2, BW / 2, N_SUB)
    a = np.abs(np.stack([channel(tx, rx, pts, freqs) for pts in traj]))
    a = a / a.mean(axis=1, keepdims=True)  # per-packet normalisation, as on the real data
    return float(np.mean(a.std(axis=0) / a.mean(axis=0)))


def simulate(geom: dict) -> dict[str, dict[str, float]]:
    out = {}
    for rx_id, rx in geom["receivers"].items():
        out[rx_id] = {k: motion_index(geom["router"], rx, trajectory(k, geom["mat"]))
                      for k in ("fall", "lie_down", "walk")}
    return out


def floor_map(geom: dict, rx, size=(5.0, 4.0), step=0.1) -> np.ndarray:
    """Motion index of a standing person swaying 5 cm at each floor point (sensitivity map)."""
    xs, ys = np.arange(0, size[0], step), np.arange(0, size[1], step)
    freqs = F0 + np.linspace(-BW / 2, BW / 2, 32)
    m = np.zeros((len(ys), len(xs)))
    for i, y in enumerate(ys):
        for j, x in enumerate(xs):
            traj = [body_points((x + 0.05 * np.sin(2 * np.pi * s), y), 1.0) for s in np.linspace(0, 1, 20)]
            a = np.abs(np.stack([channel(geom["router"], rx, pts, freqs) for pts in traj]))
            a = a / a.mean(axis=1, keepdims=True)
            m[i, j] = np.mean(a.std(axis=0) / a.mean(axis=0))
    return m


def measured(session: str | Path) -> dict[str, float]:
    """Median fall-event peak (x quiet baseline) per receiver from a real session, for the ranking check."""
    from pi.models.feature import fall_event as fe
    ev = [e for e in fe.session_events(session) if e.label == "fall"]
    i = fe.PER_RX.index("end_peak")
    return {str(r): float(np.median([e.x[k * len(fe.PER_RX) + i] for e in ev])) for k, r in enumerate(fe.RECEIVERS)}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Fresnel/multipath simulation of receiver sensitivity")
    ap.add_argument("--geometry", help="JSON with router, receivers, mat (metres)")
    ap.add_argument("--session", help="real session to compare the per-receiver ranking with")
    ap.add_argument("--out", default="data/processed/experiments")
    args = ap.parse_args()
    geom = json.loads(Path(args.geometry).read_text(encoding="utf-8")) if args.geometry else DEFAULT
    sim = simulate(geom)
    names = {"1": "A", "2": "B", "3": "C"}
    print("simulated motion index (higher = sees it more)")
    print("rx   fall     lie_down  walk     fall/lie_down")
    for r, v in sim.items():
        print(f"{names.get(r, r)}    {v['fall']:.4f}   {v['lie_down']:.4f}    {v['walk']:.4f}   {v['fall'] / v['lie_down']:.1f}x")
    result = {"geometry": geom, "simulated": sim}
    if args.session:
        meas = measured(args.session)
        sim_rank = sorted(sim, key=lambda r: -sim[r]["fall"])
        meas_rank = sorted(meas, key=lambda r: -meas[r])
        print("measured fall peak (x baseline):", {names.get(r, r): round(v, 1) for r, v in meas.items()})
        print("ranking  simulated:", [names.get(r, r) for r in sim_rank], " measured:", [names.get(r, r) for r in meas_rank],
              " match" if sim_rank == meas_rank else " differ")
        result.update(measured=meas, ranking_match=sim_rank == meas_rank)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "fresnel_sim.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, axes = plt.subplots(1, len(geom["receivers"]), figsize=(5 * len(geom["receivers"]), 4))
        for ax, (r, rx) in zip(np.atleast_1d(axes), geom["receivers"].items()):
            ax.imshow(floor_map(geom, rx), origin="lower", extent=[0, 5, 0, 4], cmap="viridis")
            ax.plot(*geom["router"][:2], "ws", ms=9)
            ax.plot(*rx[:2], "wo", ms=9)
            ax.plot(*geom["mat"], "rx", ms=10)
            ax.set_title(f"receiver {names.get(r, r)} (height {rx[2]} m)")
        plt.tight_layout()
        plt.savefig(out / "fresnel_map.png", dpi=80)
        print("saved", out / "fresnel_map.png")
    except ImportError:
        pass


if __name__ == "__main__":
    main()
