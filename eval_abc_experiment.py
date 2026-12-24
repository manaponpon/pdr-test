#!/usr/bin/env python3
"""STEP 6 & 7: Compare A (PDR only), B (PDR + Camera state), C (PDR + Camera confidence fusion)."""
from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np
import pdr_eval
import compare_pdr_camera


def load_sensor_heading_and_gyro(sensor_csv: Path):
    c_ts, c_vals = [], []
    g_ts, g_betas = [], []
    with sensor_csv.open("r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            t = float(r["t_ms"]) / 1000.0
            if r.get("compassHeading"):
                c_ts.append(t)
                c_vals.append(float(r["compassHeading"]))
            if r.get("gyroBeta"):
                g_ts.append(t)
                g_betas.append(float(r["gyroBeta"]))
    return (
        np.array(c_ts, dtype=float),
        np.array(c_vals, dtype=float),
        np.array(g_ts, dtype=float),
        np.array(g_betas, dtype=float),
    )


def wrap_deg(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


def run_trial(name: str, out_dir: Path) -> list[dict[str, object]]:
    sensor_csv = Path("data") / name / "sensor.csv"
    cam_csv = Path("outputs") / f"{name}_track" / "camera_motion.csv"

    rows = pdr_eval.read_csv(sensor_csv)
    ev, lens = compare_pdr_camera.detect_pdr_steps(rows)
    cam = compare_pdr_camera.load_camera_motion(cam_csv)
    cam_ts = np.array([c["t"] for c in cam], dtype=float)
    c_ts, c_vals, g_ts, g_betas = load_sensor_heading_and_gyro(sensor_csv)

    avg_succ = float(np.mean([float(r["tracking_success_rate"]) for r in csv.DictReader(
        (Path("outputs") / f"{name}_track" / "camera_features.csv").open("r", encoding="utf-8-sig")
    )]))
    avg_conf = float(np.mean([c["conf"] for c in cam])) if cam else 0.0

    # Gyro relative heading
    gyro_h = [0.0]
    for i in range(1, len(g_ts)):
        dt = g_ts[i] - g_ts[i - 1]
        gyro_h.append(gyro_h[-1] - g_betas[i] * dt)
    gyro_h = np.array(gyro_h, dtype=float)

    h0 = c_vals[0] if len(c_vals) else 0.0

    # A: PDR only
    xa, ya = [0.0], [0.0]
    for idx_s, i in enumerate(ev):
        t_step = rows[i]["t"]
        ci = int(np.argmin(np.abs(c_ts - t_step))) if len(c_ts) else 0
        ha = math.radians((c_vals[ci] - h0) % 360.0) if len(c_vals) else 0.0
        xa.append(xa[-1] + lens[idx_s] * math.sin(ha))
        ya.append(ya[-1] + lens[idx_s] * math.cos(ha))

    # B: PDR + Camera state confirmation
    kept_b = []
    for idx_s, i in enumerate(ev):
        t_step = rows[i]["t"]
        mask = np.abs(cam_ts - t_step) <= 0.3
        if np.any(mask):
            sub = [cam[k] for k in np.where(mask)[0]]
            conf = float(np.mean([c["conf"] for c in sub]))
            mov = float(np.mean([1.0 if c["state"] == "moving" else 0.0 for c in sub]))
            if conf > 0.4 and mov < 0.2:
                continue
        kept_b.append((idx_s, i))

    xb, yb = [0.0], [0.0]
    for idx_s, i in kept_b:
        t_step = rows[i]["t"]
        ci = int(np.argmin(np.abs(c_ts - t_step))) if len(c_ts) else 0
        hb = math.radians((c_vals[ci] - h0) % 360.0) if len(c_vals) else 0.0
        xb.append(xb[-1] + lens[idx_s] * math.sin(hb))
        yb.append(yb[-1] + lens[idx_s] * math.cos(hb))

    # C: B + Confidence-weighted heading fusion (Gyro/Camera vs Compass)
    xc, yc = [0.0], [0.0]
    fused_deg = 0.0
    prev_gyro_deg = 0.0
    for idx_s, i in kept_b:
        t_step = rows[i]["t"]
        gi = int(np.argmin(np.abs(g_ts - t_step))) if len(g_ts) else 0
        cur_gyro_deg = gyro_h[gi] if len(gyro_h) else 0.0
        d_gyro = cur_gyro_deg - prev_gyro_deg
        prev_gyro_deg = cur_gyro_deg

        ci = int(np.argmin(np.abs(c_ts - t_step))) if len(c_ts) else 0
        comp_deg = (c_vals[ci] - h0) if len(c_vals) else 0.0

        mask = np.abs(cam_ts - t_step) <= 0.3
        conf = float(np.mean([cam[k]["conf"] for k in np.where(mask)[0]])) if np.any(mask) else 0.0

        # When camera confidence is high, trust smooth gyro/camera prediction more (alpha up to 0.85)
        alpha = 0.3 + 0.55 * max(0.0, min(1.0, conf))
        pred_deg = fused_deg + d_gyro
        fused_deg = pred_deg + (1.0 - alpha) * wrap_deg(comp_deg - pred_deg)

        hc = math.radians(fused_deg)
        xc.append(xc[-1] + lens[idx_s] * math.sin(hc))
        yc.append(yc[-1] + lens[idx_s] * math.cos(hc))

    if len(ev) > 0:
        pdr_eval.svg_line(
            out_dir / f"{name}_abc_trajectory.svg",
            f"{name}: A (PDR) vs C (PDR+Camera Fusion)",
            "X (m)",
            "Y (m)",
            [("A: PDR only", list(zip(xa, ya)), "line"), ("C: PDR+Camera", list(zip(xc, yc)), "line")],
        )

    return [
        {
            "trial": name,
            "method": "A_PDR_only",
            "steps": len(ev),
            "distance_m": round(sum(lens), 3),
            "end_x_m": round(xa[-1], 3),
            "end_y_m": round(ya[-1], 3),
            "avg_tracking_success": round(avg_succ, 4),
            "avg_camera_conf": round(avg_conf, 3),
        },
        {
            "trial": name,
            "method": "B_PDR_CamState",
            "steps": len(kept_b),
            "distance_m": round(sum(lens[j] for j, _ in kept_b), 3),
            "end_x_m": round(xb[-1], 3),
            "end_y_m": round(yb[-1], 3),
            "avg_tracking_success": round(avg_succ, 4),
            "avg_camera_conf": round(avg_conf, 3),
        },
        {
            "trial": name,
            "method": "C_PDR_CamFusion",
            "steps": len(kept_b),
            "distance_m": round(sum(lens[j] for j, _ in kept_b), 3),
            "end_x_m": round(xc[-1], 3),
            "end_y_m": round(yc[-1], 3),
            "avg_tracking_success": round(avg_succ, 4),
            "avg_camera_conf": round(avg_conf, 3),
        },
    ]


def main() -> None:
    out_dir = Path("outputs/abc_experiment")
    out_dir.mkdir(parents=True, exist_ok=True)
    all_rows = []
    for name in ["cam_normal", "cam_turn", "cam_rotate_only", "cam_shake_only"]:
        all_rows.extend(run_trial(name, out_dir))

    csv_path = out_dir / "abc_summary.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)

    for r in all_rows:
        print(f"{r['trial']:16s} | {r['method']:15s} | steps={r['steps']:2d} | dist={r['distance_m']:5.2f}m | end=({r['end_x_m']:5.2f}, {r['end_y_m']:5.2f}) | succ={r['avg_tracking_success']*100:5.1f}%")


if __name__ == "__main__":
    main()
