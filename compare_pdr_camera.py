#!/usr/bin/env python3
"""STEP 5 & 7: Compare PDR-only (A) vs PDR+Camera (B/C) across trials."""
from __future__ import annotations

import csv
import math
import statistics
from pathlib import Path

import numpy as np
import pdr_eval


def detect_pdr_steps(rows):
    ts = [r["t"] for r in rows]
    mag = pdr_eval.signal(rows)
    xs = pdr_eval.one_pole_lowpass(mag, ts, 3.0)
    gyr = [
        math.sqrt(sum((v or 0) ** 2 for v in r["gyr"]))
        if all(v is not None for v in r["gyr"])
        else 0.0
        for r in rows
    ]
    peaks, valleys = pdr_eval.local_extrema(xs)
    accepted = []
    prev_peak = None
    for p in peaks:
        prior = [v for v in valleys if v < p and (prev_peak is None or v > prev_peak)]
        if not prior:
            continue
        v = prior[-1]
        amp = xs[p] - xs[v]
        dt = (ts[p] - ts[accepted[-1]]) if accepted else 999.0
        win_gyr = [gyr[k] for k in range(len(rows)) if abs(ts[k] - ts[p]) <= 0.3]
        med_gyr = statistics.median(win_gyr) if win_gyr else 0.0
        if amp < 0.45 or amp > 8.0:
            continue
        if accepted and (dt < 0.42 or dt > 2.2):
            continue
        if med_gyr > 35.0:
            continue
        accepted.append(p)
        prev_peak = p
    lens, _ = pdr_eval.stride_lengths(rows, xs, accepted, "weinberg", 0.49)
    return accepted, lens


def load_camera_motion(cam_csv: Path):
    rows = []
    with cam_csv.open("r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append({
                "t": float(r["t_ms"]) / 1000.0,
                "trans": float(r["trans_flow_mag_px"]),
                "conf": float(r["camera_confidence"]),
                "state": r["camera_state"],
                "gyro": float(r["gyro_mag_dps"]),
            })
    return rows


def main() -> None:
    trials = ["cam_normal", "cam_rotate_only", "cam_turn"]
    summary = []
    for name in trials:
        sensor_csv = Path("data") / name / "sensor.csv"
        cam_csv = Path("outputs") / f"{name}_track" / "camera_motion.csv"
        rows = pdr_eval.read_csv(sensor_csv)
        ev, lens = detect_pdr_steps(rows)
        cam = load_camera_motion(cam_csv)
        cam_ts = np.array([c["t"] for c in cam])

        # Method A: PDR only
        steps_a = len(ev)
        dist_a = sum(lens)

        # Method B/C: Filter out steps when camera is confident AND stationary/turning
        kept_idx = []
        blocked = 0
        for idx_s, i in enumerate(ev):
            t_step = rows[i]["t"]
            # Find camera frames within +/- 0.3s of step
            mask = np.abs(cam_ts - t_step) <= 0.3
            if np.any(mask):
                sub = [cam[k] for k in np.where(mask)[0]]
                avg_conf = float(np.mean([c["conf"] for c in sub]))
                moving_ratio = float(np.mean([1.0 if c["state"] == "moving" else 0.0 for c in sub]))
                # If camera is confident (>0.4) and sees almost no moving state (<0.2), reject false step
                if avg_conf > 0.4 and moving_ratio < 0.2:
                    blocked += 1
                    continue
            kept_idx.append(idx_s)

        steps_c = len(kept_idx)
        dist_c = sum(lens[j] for j in kept_idx)
        summary.append((name, steps_a, dist_a, steps_c, dist_c, blocked))
        print(
            f"{name:16s} | A(PDRのみ): {steps_a:2d}歩 ({dist_a:5.2f}m) | "
            f"C(PDR+カメラ): {steps_c:2d}歩 ({dist_c:5.2f}m) | 除外={blocked}歩"
        )

    out_csv = Path("outputs/comparison_step5.csv")
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["trial", "A_steps", "A_dist_m", "C_steps", "C_dist_m", "camera_blocked_steps"])
        for row in summary:
            w.writerow([row[0], row[1], round(row[2], 3), row[3], round(row[4], 3), row[5]])


if __name__ == "__main__":
    main()
