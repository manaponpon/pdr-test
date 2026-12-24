#!/usr/bin/env python3
"""STEP 3: OpenCV Shi-Tomasi + Lucas-Kanade feature tracking and visualization."""
from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path

import cv2
import numpy as np


def load_frame_times(frames_csv: Path) -> list[float]:
    if not frames_csv.exists():
        return []
    times: list[float] = []
    with frames_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            val = row.get("callback_t_ms")
            if val is not None and val != "":
                try:
                    times.append(float(val))
                except ValueError:
                    pass
    return times


def track_video(
    trial_dir: Path,
    out_dir: Path,
    max_corners: int = 120,
    quality_level: float = 0.01,
    min_distance: int = 15,
) -> dict[str, float]:
    video_path = trial_dir / "video.mp4"
    if not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")

    frame_times = load_frame_times(trial_dir / "frames.csv")

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Failed to open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    out_dir.mkdir(parents=True, exist_ok=True)
    vis_path = out_dir / "tracked_video.mp4"
    csv_path = out_dir / "camera_features.csv"

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(vis_path), fourcc, fps, (width, height))

    feature_params = dict(
        maxCorners=max_corners,
        qualityLevel=quality_level,
        minDistance=min_distance,
        blockSize=7,
    )
    lk_params = dict(
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )

    ret, prev_frame = cap.read()
    if not ret:
        raise RuntimeError("Could not read first frame.")

    prev_gray = cv2.cvtColor(prev_frame, cv2.COLOR_BGR2GRAY)
    p0 = cv2.goodFeaturesToTrack(prev_gray, mask=None, **feature_params)

    rows_out: list[list[object]] = []
    frame_idx = 0
    prev_t_ms = frame_times[0] if frame_times else 0.0

    success_rates: list[float] = []
    mean_flows: list[float] = []

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        frame_idx += 1

        t_ms = (
            frame_times[frame_idx]
            if frame_idx < len(frame_times)
            else frame_idx * (1000.0 / fps)
        )
        dt_ms = max(1.0, t_ms - prev_t_ms)
        prev_t_ms = t_ms

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        vis = frame.copy()

        detected = len(p0) if p0 is not None else 0
        tracked = 0
        success_rate = 0.0
        mean_flow = 0.0
        median_flow = 0.0
        flow_dx = 0.0
        flow_dy = 0.0
        flow_angle = 0.0
        flow_std = 0.0

        good_new = None
        if p0 is not None and len(p0) > 0:
            p1, st, _err = cv2.calcOpticalFlowPyrLK(prev_gray, gray, p0, None, **lk_params)
            if p1 is not None and st is not None:
                mask = st.flatten() == 1
                good_new = p1[mask]
                good_old = p0[mask]
                tracked = len(good_new)
                if detected > 0:
                    success_rate = tracked / detected

                if tracked > 0:
                    diffs = good_new.reshape(-1, 2) - good_old.reshape(-1, 2)
                    mags = np.linalg.norm(diffs, axis=1)
                    mean_flow = float(np.mean(mags))
                    median_flow = float(np.median(mags))
                    flow_std = float(np.std(mags))
                    flow_dx = float(np.median(diffs[:, 0]))
                    flow_dy = float(np.median(diffs[:, 1]))
                    flow_angle = math.degrees(math.atan2(flow_dy, flow_dx))

                    for new_pt, old_pt in zip(good_new, good_old):
                        a, b = new_pt.ravel()
                        c, d = old_pt.ravel()
                        cv2.line(vis, (int(c), int(d)), (int(a), int(b)), (0, 0, 255), 2)
                        cv2.circle(vis, (int(a), int(b)), 3, (0, 255, 0), -1)

        success_rates.append(success_rate)
        mean_flows.append(mean_flow)

        cv2.putText(
            vis,
            f"F:{frame_idx} Pts:{tracked}/{detected} ({success_rate*100:.0f}%) Flow:{median_flow:.1f}px",
            (15, 35),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.8,
            (255, 255, 0),
            2,
        )
        writer.write(vis)

        rows_out.append([
            frame_idx,
            round(t_ms, 2),
            round(dt_ms, 2),
            detected,
            tracked,
            round(success_rate, 4),
            round(mean_flow, 3),
            round(median_flow, 3),
            round(flow_dx, 3),
            round(flow_dy, 3),
            round(flow_angle, 2),
            round(flow_std, 3),
        ])

        prev_gray = gray
        if good_new is None or len(good_new) < max(25, int(max_corners * 0.4)):
            p0 = cv2.goodFeaturesToTrack(prev_gray, mask=None, **feature_params)
        else:
            p0 = good_new.reshape(-1, 1, 2)

    cap.release()
    writer.release()

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "frame_idx",
            "t_ms",
            "dt_ms",
            "detected_points",
            "tracked_points",
            "tracking_success_rate",
            "mean_flow_px",
            "median_flow_px",
            "flow_dx_px",
            "flow_dy_px",
            "flow_angle_deg",
            "flow_std_px",
        ])
        w.writerows(rows_out)

    return {
        "frames": frame_idx,
        "avg_success_rate": float(np.mean(success_rates)) if success_rates else 0.0,
        "avg_mean_flow_px": float(np.mean(mean_flows)) if mean_flows else 0.0,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="OpenCV feature tracking for PDR camera trials.")
    ap.add_argument("--input", required=True, help="Trial directory containing video.mp4")
    ap.add_argument("--out", required=True, help="Output directory")
    args = ap.parse_args()

    stats = track_video(Path(args.input), Path(args.out))
    print(f"Processed {stats['frames']} frames.")
    print(f"Average tracking success rate: {stats['avg_success_rate']*100:.1f}%")
    print(f"Average mean flow: {stats['avg_mean_flow_px']:.2f} px/frame")


if __name__ == "__main__":
    main()
