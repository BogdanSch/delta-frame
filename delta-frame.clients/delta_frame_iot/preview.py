from __future__ import annotations

import base64
import tkinter as tk

import cv2
import numpy as np

from .config import StationConfig
from .hardware import StationHardware
from .telemetry import evaluate_telemetry

PREVIEW_WIDTH = 640
PREVIEW_HEIGHT = 360


def _fit_frame_bgr(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    """Resize a BGR frame to fit inside (width, height) with letterboxing."""
    if frame.ndim == 2:
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    src_h, src_w = frame.shape[:2]
    scale = min(width / src_w, height / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)

    canvas = np.full((height, width, 3), 24, dtype=np.uint8)
    y_off = (height - new_h) // 2
    x_off = (width - new_w) // 2
    canvas[y_off : y_off + new_h, x_off : x_off + new_w] = resized
    return canvas


def _bgr_to_photoimage(frame: np.ndarray) -> tk.PhotoImage:
    ok, buf = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError("Не вдалося закодувати кадр попереднього перегляду в PNG.")
    encoded = base64.b64encode(buf.tobytes())
    return tk.PhotoImage(data=encoded)


def show_capture_preview(
    hw: StationHardware,
    cfg: StationConfig,
    *,
    angle_id: int,
    angle_name: str,
    idx: int,
    total: int,
    target_distance_cm: float,
    target_lux: int,
    tolerance_margin_cm: float,
    refresh_ms: int = 300,
) -> bool:
    """Open a compact Tkinter preview window with live camera feed and sensor metrics.

    Returns True if the preview window ran and closed normally, or False if no GUI
    display is available so the caller can fall back to a terminal prompt.
    """
    try:
        root = tk.Tk()
    except tk.TclError:
        return False

    root.title(f"DeltaFrame Preview — [{idx}/{total}] {angle_name}")
    root.resizable(False, False)
    root.configure(padx=12, pady=12)

    header = tk.Label(
        root,
        text=f"[{idx}/{total}] Ракурс #{angle_id} ({angle_name})",
        font=("Segoe UI", 12, "bold"),
        anchor="w",
    )
    header.pack(fill="x", pady=(0, 8))

    image_label = tk.Label(root, bg="#181818", width=PREVIEW_WIDTH, height=PREVIEW_HEIGHT)
    image_label.pack()

    metrics_frame = tk.Frame(root)
    metrics_frame.pack(fill="x", pady=(10, 6))

    dist_label = tk.Label(metrics_frame, font=("Consolas", 11), anchor="w")
    dist_label.pack(fill="x")

    lux_label = tk.Label(metrics_frame, font=("Consolas", 11), anchor="w")
    lux_label.pack(fill="x", pady=(2, 0))

    hint_label = tk.Label(
        metrics_frame,
        font=("Segoe UI", 9),
        anchor="w",
        justify="left",
        wraplength=PREVIEW_WIDTH,
    )
    hint_label.pack(fill="x", pady=(4, 0))

    state: dict[str, object] = {"after_id": None, "photo": None, "closed": False}

    def close_window(_event=None) -> None:
        if state["closed"]:
            return
        state["closed"] = True
        after_id = state.get("after_id")
        if after_id is not None:
            try:
                root.after_cancel(str(after_id))
            except tk.TclError:
                pass
        root.destroy()

    def update_preview() -> None:
        if state["closed"]:
            return

        try:
            frame = hw.preview_frame(angle_name=angle_name)
            fitted = _fit_frame_bgr(frame, PREVIEW_WIDTH, PREVIEW_HEIGHT)
            photo = _bgr_to_photoimage(fitted)
            state["photo"] = photo  # keep reference alive for Tkinter
            image_label.configure(image=photo)
        except Exception as exc:
            image_label.configure(text=f"Помилка камери: {exc}", fg="#cf222e")

        try:
            measured_d = round(hw.read_distance_cm() + cfg.distance_offset_cm, 2)
            measured_l = max(0, int(round(hw.read_lux() * cfg.lux_scale_factor)))
            ev = evaluate_telemetry(
                measured_distance_cm=measured_d,
                measured_lux=measured_l,
                target_distance_cm=target_distance_cm,
                target_lux=target_lux,
                tolerance_margin_cm=tolerance_margin_cm,
                lux_tolerance_ratio=cfg.lux_tolerance_ratio,
            )
            dist_color = "#1b7f37" if ev.distance_ok else "#cf222e"
            lux_color = "#1b7f37" if ev.lux_ok else "#cf222e"
            lux_pct = int(round(cfg.lux_tolerance_ratio * 100))

            dist_label.configure(
                text=(
                    f"VL53L0X: {ev.distance_cm:6.2f} см  "
                    f"(ціль: {target_distance_cm:.2f} ± {tolerance_margin_cm:.2f} см)"
                ),
                fg=dist_color,
            )
            lux_label.configure(
                text=(
                    f"BH1750:  {ev.lux:6d} лк  "
                    f"(ціль: {target_lux} ± {lux_pct}%)"
                ),
                fg=lux_color,
            )
            if ev.hints:
                hint_label.configure(text=" • ".join(ev.hints), fg="#9a6700")
            else:
                hint_label.configure(
                    text="Телеметрія в межах допуску — можна робити знімок.",
                    fg="#1b7f37",
                )
        except Exception as exc:
            dist_label.configure(text=f"Помилка датчиків: {exc}", fg="#cf222e")
            lux_label.configure(text="")
            hint_label.configure(text="")

        state["after_id"] = root.after(refresh_ms, update_preview)

    capture_btn = tk.Button(
        root,
        text="Зробити знімок (Enter / Space)",
        font=("Segoe UI", 10, "bold"),
        command=close_window,
        pady=6,
    )
    capture_btn.pack(fill="x", pady=(6, 0))

    root.bind("<Return>", close_window)
    root.bind("<space>", close_window)
    root.protocol("WM_DELETE_WINDOW", close_window)

    update_preview()
    root.mainloop()
    return True
