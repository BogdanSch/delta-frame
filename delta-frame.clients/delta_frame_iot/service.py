from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .api import ApiError, DeltaFrameApiClient
from .config import DEFAULT_CONFIG_PATH, DEFAULT_TOKENS_PATH, StationConfig, save_config
from .hardware import StationHardware, create_hardware
from .storage import OfflineQueueStore, utc_now_iso
from .telemetry import (
    assess_image_quality,
    compute_clock_drift_sec,
    compute_distance_offset,
    compute_lux_scale,
    compute_retry_backoff_sec,
    evaluate_telemetry,
    process_distance_burst,
    process_lux_burst,
)

class StationService:
    """Координація бізнес-логіки, калібрування, офлайн-черги та взаємодії із сервером."""

    def __init__(
        self,
        cfg: StationConfig,
        *,
        config_path: Path = DEFAULT_CONFIG_PATH,
        tokens_path: Path = DEFAULT_TOKENS_PATH,
        force_mock: bool = False,
    ) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.tokens_path = tokens_path
        self.force_mock = force_mock
        self.store = OfflineQueueStore(cfg.storage_path())
        self.api = DeltaFrameApiClient(cfg, tokens_path=tokens_path)

    def _collect_raw_burst(self, hw: StationHardware) -> tuple[list[float], list[float]]:
        distances: list[float] = []
        luxes: list[float] = []
        for idx in range(self.cfg.burst_samples):
            distances.append(hw.read_distance_cm())
            luxes.append(hw.read_lux())
            if idx < self.cfg.burst_samples - 1 and self.cfg.sample_interval_sec > 0:
                time.sleep(self.cfg.sample_interval_sec)
        return distances, luxes

    def calibrate_distance(self, known_cm: float) -> dict[str, Any]:
        hw = create_hardware(self.cfg, force_mock=self.force_mock)
        try:
            hw.set_mock_context(target_distance_cm=known_cm - 0.8)  # імітуємо систематичний зсув
            raw_d, _ = self._collect_raw_burst(hw)
            new_offset, filtered_median = compute_distance_offset(
                known_cm, raw_d, z_threshold=self.cfg.mad_z_threshold
            )
            self.cfg.distance_offset_cm = new_offset
            save_config(self.cfg, self.config_path)
            return {
                "known_cm": known_cm,
                "filtered_median_raw_cm": filtered_median,
                "new_distance_offset_cm": new_offset,
                "raw_samples": raw_d,
            }
        finally:
            hw.close()

    def calibrate_lux(self, reference_lux: float) -> dict[str, Any]:
        hw = create_hardware(self.cfg, force_mock=self.force_mock)
        try:
            hw.set_mock_context(target_lux=reference_lux * 0.92)  # імітуємо коефіцієнт 1.087
            _, raw_l = self._collect_raw_burst(hw)
            new_scale, filtered_median = compute_lux_scale(
                reference_lux, raw_l, z_threshold=self.cfg.mad_z_threshold
            )
            self.cfg.lux_scale_factor = new_scale
            save_config(self.cfg, self.config_path)
            return {
                "reference_lux": reference_lux,
                "filtered_median_raw_lux": filtered_median,
                "new_lux_scale_factor": new_scale,
                "raw_samples": raw_l,
            }
        finally:
            hw.close()

    def resolve_tool(self, qr_code: str, *, offline: bool = False) -> dict[str, Any]:
        if not offline:
            try:
                tool = self.api.get_tool_by_qr(qr_code)
                self.store.cache_tool(qr_code, tool)
                return tool
            except ApiError:
                raise
            except Exception:
                # Переходимо на локальний кеш, якщо сервер тимчасово недоступний
                pass

        cached = self.store.get_cached_tool(qr_code)
        if cached is not None:
            return cached
        raise RuntimeError(
            f"Інструмент із QR '{qr_code}' недоступний офлайн і відсутній у локальному кеші."
        )

    def run_inspection_session(
        self,
        *,
        tool: dict[str, Any],
        session_type: str,
        worker_id: int | None = None,
        mock_image_map: dict[int, Path] | None = None,
        simulate_bad_lux: bool = False,
        force_capture: bool = False,
        auto_sync: bool = True,
        on_before_capture: (
            Callable[[StationHardware, int, str, int, int, float, int, float], None]
            | None
        ) = None,
    ) -> dict[str, Any]:
        angles = tool.get("camera_angles") or []
        if not angles:
            raise ValueError("Для обраного інструменту не налаштовано жодного ракурсу зйомки.")

        session_id = str(uuid.uuid4())
        created_at = utc_now_iso()
        hw = create_hardware(self.cfg, force_mock=self.force_mock)
        captured_photos: list[dict[str, Any]] = []
        angle_reports: list[dict[str, Any]] = []

        try:
            for i, angle in enumerate(angles, 1):
                angle_id = int(angle["id"])
                angle_name = str(angle.get("name", f"angle_{angle_id}"))
                target_d = float(angle["target_distance_cm"])
                target_l = int(angle["target_lux"])
                margin = float(angle["tolerance_margin_cm"])
                override_img = (mock_image_map or {}).get(angle_id)

                hw.set_mock_context(
                    angle_id=angle_id,
                    target_distance_cm=target_d,
                    target_lux=float(target_l),
                    simulate_bad_lux=simulate_bad_lux,
                    override_image_path=override_img,
                )
                if on_before_capture is not None:
                    on_before_capture(
                        hw,
                        angle_id,
                        angle_name,
                        i,
                        len(angles),
                        target_d,
                        target_l,
                        margin,
                    )
                raw_d, raw_l = self._collect_raw_burst(hw)
                d_res = process_distance_burst(
                    raw_d,
                    offset_cm=self.cfg.distance_offset_cm,
                    z_threshold=self.cfg.mad_z_threshold,
                )
                l_res = process_lux_burst(
                    raw_l,
                    scale_factor=self.cfg.lux_scale_factor,
                    z_threshold=self.cfg.mad_z_threshold,
                )
                telemetry_eval = evaluate_telemetry(
                    measured_distance_cm=d_res.calibrated_value,
                    measured_lux=int(l_res.calibrated_value),
                    target_distance_cm=target_d,
                    target_lux=target_l,
                    tolerance_margin_cm=margin,
                    lux_tolerance_ratio=self.cfg.lux_tolerance_ratio,
                )

                if not telemetry_eval.is_telemetry_valid and not force_capture:
                    raise RuntimeError(
                        f"Ракурс '{angle_name}' (ID {angle_id}): телеметрія поза допуском. "
                        + " ".join(telemetry_eval.hints)
                    )

                photo_id = str(uuid.uuid4())
                out_path = self.store.photos_dir / f"{session_id}_{angle_id}_{photo_id[:8]}.jpg"
                hw.capture_image(out_path, angle_name=angle_name)

                img_report = assess_image_quality(
                    out_path,
                    min_sharpness=self.cfg.min_sharpness,
                    min_luma=self.cfg.min_luma,
                    max_luma=self.cfg.max_luma,
                    max_clipped_ratio=self.cfg.max_clipped_ratio,
                )
                if not img_report.is_acceptable and not force_capture:
                    out_path.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"Ракурс '{angle_name}': кадр не пройшов локальний контроль якості. "
                        + " ".join(img_report.issues)
                    )

                photo_entry = {
                    "id": photo_id,
                    "angle_id": angle_id,
                    "local_path": str(out_path),
                    "source_device": "IOT",
                    "measured_distance_cm": telemetry_eval.distance_cm,
                    "measured_lux": telemetry_eval.lux,
                    "is_telemetry_valid": telemetry_eval.is_telemetry_valid,
                    "quality_score": telemetry_eval.quality_score,
                    "sharpness": img_report.sharpness,
                    "timestamp": utc_now_iso(),
                }
                captured_photos.append(photo_entry)
                angle_reports.append(
                    {
                        "angle_id": angle_id,
                        "angle_name": angle_name,
                        "distance_filtered": d_res,
                        "lux_filtered": l_res,
                        "evaluation": telemetry_eval,
                        "image_quality": img_report,
                        "photo_id": photo_id,
                    }
                )
        finally:
            hw.close()

        self.store.enqueue_session(
            session_id=session_id,
            tool_id=str(tool["id"]),
            worker_id=worker_id,
            session_type=session_type,
            created_at=created_at,
            photos=captured_photos,
        )

        sync_summary = self.flush_queue(limit=5) if auto_sync else None
        return {
            "session_id": session_id,
            "angles": angle_reports,
            "sync_summary": sync_summary,
        }

    def flush_queue(self, limit: int = 10) -> dict[str, Any]:
        due = self.store.get_due_sessions(limit=limit)
        synced = 0
        failed = 0
        details: list[dict[str, Any]] = []

        for s_row, p_rows in due:
            session_id = s_row["id"]
            try:
                manifest, file_pairs = self.store.build_manifest(s_row, p_rows)
                resp = self.api.batch_sync(manifest, file_pairs)
                self.store.mark_synced(session_id)
                synced += 1
                details.append(
                    {
                        "session_id": session_id,
                        "status": "SYNCED",
                        "synced_photos_count": resp.get("synced_photos_count"),
                        "created_defects_count": resp.get("created_defects_count"),
                    }
                )
            except Exception as exc:
                attempts = int(s_row["attempts"]) + 1
                delay_sec = compute_retry_backoff_sec(
                    attempts,
                    base_sec=self.cfg.retry_base_sec,
                    max_sec=self.cfg.retry_max_sec,
                )
                next_retry = (
                    datetime.now(timezone.utc) + timedelta(seconds=delay_sec)
                ).isoformat().replace("+00:00", "Z")
                self.store.mark_failed(session_id, str(exc), next_retry)
                failed += 1
                details.append(
                    {
                        "session_id": session_id,
                        "status": "FAILED",
                        "error": str(exc),
                        "retry_in_sec": delay_sec,
                    }
                )

        return {"checked": len(due), "synced": synced, "failed": failed, "details": details}

    def get_status(self, check_server: bool = True) -> dict[str, Any]:
        info: dict[str, Any] = {
            "station_id": self.cfg.station_id,
            "api_base_url": self.cfg.normalized_base_url(),
            "hardware_mode": "mock" if self.force_mock else self.cfg.hardware_mode,
            "distance_offset_cm": self.cfg.distance_offset_cm,
            "lux_scale_factor": self.cfg.lux_scale_factor,
            "queue": self.store.get_stats(),
        }
        if check_server:
            try:
                server_status = self.api.get_sync_status()
                server_time = server_status.get("server_time")
                info["server_sync"] = server_status
                if server_time:
                    info["clock_drift_sec"] = compute_clock_drift_sec(server_time)
            except Exception as exc:
                info["server_sync_error"] = str(exc)
        return info