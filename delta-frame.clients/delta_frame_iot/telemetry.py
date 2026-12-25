from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np


@dataclass(frozen=True)
class FilteredMeasurement:
    raw_samples: list[float]
    inliers: list[float]
    outliers: list[float]
    median: float
    mean: float
    std: float
    cv_ratio: float
    calibrated_value: float
    is_stable: bool


@dataclass(frozen=True)
class TelemetryEvaluation:
    distance_cm: float
    lux: int
    distance_error_cm: float
    lux_relative_error: float
    distance_ok: bool
    lux_ok: bool
    is_telemetry_valid: bool
    quality_score: float
    hints: list[str]


@dataclass(frozen=True)
class ImageQualityReport:
    sharpness: float
    mean_luma: float
    dark_clipped_ratio: float
    bright_clipped_ratio: float
    is_sharp: bool
    is_exposed: bool
    is_acceptable: bool
    issues: list[str]


def filter_burst_mad(
    samples: list[float],
    z_threshold: float = 3.5,
) -> tuple[list[float], list[float], float]:
    """Робастне відсікання викидів через медіану та модифіковану Z-оцінку (MAD)."""
    if not samples:
        raise ValueError("Список вимірів порожній.")

    arr = np.asarray(samples, dtype=np.float64)
    median = float(np.median(arr))
    abs_dev = np.abs(arr - median)
    mad = float(np.median(abs_dev))

    if mad == 0.0:
        inliers = arr[abs_dev == 0.0].tolist()
        outliers = arr[abs_dev != 0.0].tolist()
        return inliers, outliers, median

    modified_z = 0.6745 * abs_dev / mad
    mask = modified_z <= z_threshold
    if not np.any(mask):
        return [median], arr.tolist(), median

    return arr[mask].tolist(), arr[~mask].tolist(), median


def process_distance_burst(
    raw_cm_samples: list[float],
    offset_cm: float = 0.0,
    z_threshold: float = 3.5,
    max_cv: float = 0.05,
) -> FilteredMeasurement:
    inliers, outliers, median = filter_burst_mad(raw_cm_samples, z_threshold=z_threshold)
    arr = np.asarray(inliers, dtype=np.float64)
    mean_val = float(np.mean(arr))
    std_val = float(np.std(arr))
    cv_ratio = (std_val / abs(mean_val)) if abs(mean_val) > 1e-6 else 0.0
    calibrated = round(mean_val + offset_cm, 2)

    return FilteredMeasurement(
        raw_samples=[round(x, 2) for x in raw_cm_samples],
        inliers=[round(x, 2) for x in inliers],
        outliers=[round(x, 2) for x in outliers],
        median=round(median, 2),
        mean=round(mean_val, 2),
        std=round(std_val, 3),
        cv_ratio=round(cv_ratio, 4),
        calibrated_value=calibrated,
        is_stable=cv_ratio <= max_cv,
    )


def process_lux_burst(
    raw_lux_samples: list[float],
    scale_factor: float = 1.0,
    z_threshold: float = 3.5,
    max_cv: float = 0.10,
) -> FilteredMeasurement:
    inliers, outliers, median = filter_burst_mad(raw_lux_samples, z_threshold=z_threshold)
    arr = np.asarray(inliers, dtype=np.float64)
    mean_val = float(np.mean(arr))
    std_val = float(np.std(arr))
    cv_ratio = (std_val / abs(mean_val)) if abs(mean_val) > 1e-6 else 0.0
    calibrated = float(max(0, int(round(mean_val * scale_factor))))

    return FilteredMeasurement(
        raw_samples=[round(x, 1) for x in raw_lux_samples],
        inliers=[round(x, 1) for x in inliers],
        outliers=[round(x, 1) for x in outliers],
        median=round(median, 1),
        mean=round(mean_val, 1),
        std=round(std_val, 2),
        cv_ratio=round(cv_ratio, 4),
        calibrated_value=calibrated,
        is_stable=cv_ratio <= max_cv,
    )


def compute_distance_offset(
    known_cm: float,
    raw_cm_samples: list[float],
    z_threshold: float = 3.5,
) -> tuple[float, float]:
    """Обчислює поправку нуля: offset = відома_відстань - фільтрована_медіана."""
    inliers, _, _ = filter_burst_mad(raw_cm_samples, z_threshold=z_threshold)
    filtered_median = float(np.median(np.asarray(inliers, dtype=np.float64)))
    return round(known_cm - filtered_median, 3), round(filtered_median, 3)


def compute_lux_scale(
    reference_lux: float,
    raw_lux_samples: list[float],
    z_threshold: float = 3.5,
) -> tuple[float, float]:
    """Обчислює множник калібрування: scale = еталонні_люкси / фільтрована_медіана."""
    if reference_lux <= 0:
        raise ValueError("reference_lux має бути більшим за 0.")
    inliers, _, _ = filter_burst_mad(raw_lux_samples, z_threshold=z_threshold)
    filtered_median = float(np.median(np.asarray(inliers, dtype=np.float64)))
    if filtered_median <= 0:
        raise ValueError("Датчик зафіксував нульову освітленість — калібрування неможливе.")
    return round(reference_lux / filtered_median, 4), round(filtered_median, 2)


def evaluate_telemetry(
    measured_distance_cm: float,
    measured_lux: int,
    target_distance_cm: float,
    target_lux: int,
    tolerance_margin_cm: float,
    lux_tolerance_ratio: float = 0.25,
) -> TelemetryEvaluation:
    """Перевірка телеметрії (узгоджена із сервером) та інтегральна оцінка Q ∈ [0, 1]."""
    hints: list[str] = []

    d_diff = measured_distance_cm - target_distance_cm
    d_err = abs(d_diff)
    distance_ok = d_err <= tolerance_margin_cm
    d_norm = (d_err / tolerance_margin_cm) if tolerance_margin_cm > 0 else (0.0 if d_err == 0 else float("inf"))

    if not distance_ok:
        delta = round(d_err, 1)
        if d_diff > 0:
            hints.append(f"Наблизьте інструмент до камери приблизно на {delta} см.")
        else:
            hints.append(f"Відсуньте інструмент від камери приблизно на {delta} см.")

    if target_lux <= 0:
        l_rel = 0.0 if measured_lux == 0 else float("inf")
        lux_ok = measured_lux == 0
    else:
        l_rel = abs(measured_lux - target_lux) / target_lux
        lux_ok = l_rel <= lux_tolerance_ratio

    if not lux_ok:
        l_delta = abs(target_lux - measured_lux)
        if measured_lux < target_lux:
            hints.append(f"Підсильте освітлення приблизно на {l_delta} лк.")
        else:
            hints.append(f"Зменште освітлення приблизно на {l_delta} лк.")

    l_norm = (l_rel / lux_tolerance_ratio) if lux_tolerance_ratio > 0 else float("inf")

    d_score = max(0.0, 1.0 - 0.5 * d_norm)
    l_score = max(0.0, 1.0 - 0.5 * l_norm)
    quality_score = round(0.5 * d_score + 0.5 * l_score, 4)

    return TelemetryEvaluation(
        distance_cm=round(measured_distance_cm, 2),
        lux=int(measured_lux),
        distance_error_cm=round(d_err, 2),
        lux_relative_error=round(l_rel, 4) if l_rel != float("inf") else 1.0,
        distance_ok=distance_ok,
        lux_ok=lux_ok,
        is_telemetry_valid=distance_ok and lux_ok,
        quality_score=quality_score,
        hints=hints,
    )


def assess_image_quality(
    image_path: Path,
    min_sharpness: float = 80.0,
    min_luma: float = 40.0,
    max_luma: float = 225.0,
    max_clipped_ratio: float = 0.10,
) -> ImageQualityReport:
    """Оцінювання різкості (дисперсія лапласіана) та експозиції кадру."""
    raw_bytes = np.fromfile(str(image_path), dtype=np.uint8)
    gray = cv2.imdecode(raw_bytes, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError(f"Не вдалося декодувати зображення: {image_path}")

    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    mean_luma = float(gray.mean())
    dark_ratio = float((gray <= 5).mean())
    bright_ratio = float((gray >= 250).mean())

    issues: list[str] = []
    is_sharp = sharpness >= min_sharpness
    if not is_sharp:
        issues.append(f"Низька різкість кадру ({sharpness:.1f} < {min_sharpness:.1f}).")

    is_exposed = (
        min_luma <= mean_luma <= max_luma
        and dark_ratio <= max_clipped_ratio
        and bright_ratio <= max_clipped_ratio
    )
    if mean_luma < min_luma:
        issues.append(f"Кадр затемний (середня яскравість {mean_luma:.1f} < {min_luma:.1f}).")
    elif mean_luma > max_luma:
        issues.append(f"Кадр пересвітлений (середня яскравість {mean_luma:.1f} > {max_luma:.1f}).")
    if dark_ratio > max_clipped_ratio:
        issues.append(f"Забагато провалених тіней ({dark_ratio * 100:.1f} %).")
    if bright_ratio > max_clipped_ratio:
        issues.append(f"Забагато засвічених ділянок ({bright_ratio * 100:.1f} %).")

    return ImageQualityReport(
        sharpness=round(sharpness, 2),
        mean_luma=round(mean_luma, 2),
        dark_clipped_ratio=round(dark_ratio, 4),
        bright_clipped_ratio=round(bright_ratio, 4),
        is_sharp=is_sharp,
        is_exposed=is_exposed,
        is_acceptable=is_sharp and is_exposed,
        issues=issues,
    )


def compute_retry_backoff_sec(
    attempts: int,
    base_sec: float = 5.0,
    max_sec: float = 300.0,
    jitter_ratio: float = 0.15,
) -> float:
    """Експоненційна затримка повтору синхронізації з випадковим відхиленням (jitter)."""
    exponent = max(0, attempts - 1)
    raw_delay = min(max_sec, base_sec * (2**exponent))
    jitter = raw_delay * jitter_ratio * random.uniform(-1.0, 1.0)
    return round(max(1.0, raw_delay + jitter), 2)


def compute_clock_drift_sec(server_time_iso: str) -> float:
    """Різниця локального UTC-часу станції відносно часу сервера (у секундах)."""
    normalized = server_time_iso.replace("Z", "+00:00")
    server_dt = datetime.fromisoformat(normalized)
    if server_dt.tzinfo is None:
        server_dt = server_dt.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - server_dt).total_seconds(), 2)