#!/usr/bin/env python3
"""STEP 4: Estimate rotation-compensated camera motion by fusing optical flow and gyro."""
from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path

import numpy as np


def load_gyro(sensor_csv: Path) -> tuple[np.ndarray, np.ndarray]:
    ts, gs = [], []
    with sensor_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            t = r.get("t_ms")
            ga, gb, gg = r.get("gyroAlpha"), r.get("gyroBeta"), r.get("gyroGamma")
            if t and ga and gb and gg:
                try:
                    ts.append(float(t))
                    gs.append([float(ga), float(gb), float(gg)])
                except ValueError:
                    pass
    return np.array(ts, dtype=float), np.array(gs, dtype=float)


def estimate_motion(
    sensor_csv: Path,
    features_csv: Path,
    out_csv: Path,
    img_width: int = 1280,
    hfov_deg: float = 65.0,
) -> dict[str, float]:
    g_ts, g_vals = load_gyro(sensor_csv)
    if len(g_ts) == 0:
        raise RuntimeError(f"No valid gyro rows found in {sensor_csv}")

    f_px = img_width / (2.0 * math.tan(math.radians(hfov_deg / 2.0)))

    rows_out: list[list[object]] = []
    raw_mags: list[float] = []
    comp_mags: list[float] = []
    confs: list[float] = []

    with features_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        prev_t = None
        for r in reader:
            f_idx = int(r["frame_idx"])
            t_ms = float(r["t_ms"])
            dt_ms = float(r["dt_ms"])
            dt_s = dt_ms / 1000.0
            if prev_t is None:
                prev_t = t_ms - dt_ms

            dx = float(r["flow_dx_px"])
            dy = float(r["flow_dy_px"])
            succ = float(r["tracking_success_rate"])
            flow_std = float(r["flow_std_px"])

            # Gyro average in [prev_t, t_ms]
            mask = (g_ts >= prev_t) & (g_ts <= t_ms)
            if np.any(mask):
                g_mean = np.mean(g_vals[mask], axis=0)
            else:
                idx = int(np.argmin(np.abs(g_ts - t_ms)))
                g_mean = g_vals[idx]
            prev_t = t_ms

            # iOS Safari DeviceMotion rotationRate (deg/s) in portrait chest-held posture:
            # beta (index 1): horizontal yaw-like rotation -> screen dx
            # alpha (index 0): vertical pitch-like rotation -> screen dy
            gyro_mag = float(np.linalg.norm(g_mean))
            d_yaw_rad = math.radians(g_mean[1] * dt_s)
            d_pitch_rad = math.radians(g_mean[0] * dt_s)

            # Approximate rotational optical flow in pixels
            rot_dx = f_px * d_yaw_rad
            rot_dy = -f_px * d_pitch_rad

            trans_dx = dx - rot_dx
            trans_dy = dy - rot_dy
            raw_mag = math.hypot(dx, dy)
            trans_mag = math.hypot(trans_dx, trans_dy)
            trans_angle = math.degrees(math.atan2(trans_dy, trans_dx))

            # Confidence: high tracking success and low flow variance
            stability = 1.0 / (1.0 + flow_std / 10.0)
            confidence = max(0.0, min(1.0, succ * stability))

            if gyro_mag > 35.0:
                state = "turning"
            elif trans_mag < 1.2:
                state = "stationary"
            else:
                state = "moving"

            raw_mags.append(raw_mag)
            comp_mags.append(trans_mag)
            confs.append(confidence)

            rows_out.append([
                f_idx,
                round(t_ms, 2),
                round(dt_ms, 2),
                round(raw_mag, 3),
                round(trans_mag, 3),
                round(trans_dx, 3),
                round(trans_dy, 3),
                round(trans_angle, 2),
                round(gyro_mag, 2),
                round(succ, 4),
                round(confidence, 4),
                state,
            ])

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "frame_idx",
            "t_ms",
            "dt_ms",
            "raw_flow_mag_px",
            "trans_flow_mag_px",
            "trans_dx_px",
            "trans_dy_px",
            "trans_angle_deg",
            "gyro_mag_dps",
            "tracking_success_rate",
            "camera_confidence",
            "camera_state",
        ])
        w.writerows(rows_out)

    return {
        "frames": len(rows_out),
        "avg_raw_px": float(np.mean(raw_mags)) if raw_mags else 0.0,
        "avg_trans_px": float(np.mean(comp_mags)) if comp_mags else 0.0,
        "avg_conf": float(np.mean(confs)) if confs else 0.0,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Rotation-compensated camera motion estimation.")
    ap.add_argument("--sensor", required=True, help="Path to sensor.csv")
    ap.add_argument("--features", required=True, help="Path to camera_features.csv")
    ap.add_argument("--out", required=True, help="Output CSV path")
    args = ap.parse_args()

    stats = estimate_motion(Path(args.sensor), Path(args.features), Path(args.out))
    print(f"Estimated motion for {stats['frames']} frames.")
    print(f"Avg raw flow: {stats['avg_raw_px']:.2f} px -> Rotation-compensated: {stats['avg_trans_px']:.2f} px")
    print(f"Avg camera confidence: {stats['avg_conf']:.3f}")


if __name__ == "__main__":
    main()
