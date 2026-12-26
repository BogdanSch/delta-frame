from __future__ import annotations

import json
import os
from dataclasses import MISSING, asdict, dataclass, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from decouple import config as decouple_config

DEFAULT_CONFIG_PATH = Path("iot_data/config.json")
DEFAULT_TOKENS_PATH = Path("iot_data/tokens.json")

ALLOWED_HARDWARE_MODES = {"mock", "real"}

@dataclass
class StationConfig:
    def __init__(self, station_id: str = "", api_base_url: str = "", **kwargs) -> None:
        for field in fields(self):
            if field.default is not MISSING:
                setattr(self, field.name, field.default)
            elif field.default_factory is not MISSING:
                setattr(self, field.name, field.default_factory())

        self.station_id = station_id
        self.api_base_url = api_base_url

        for key, value in kwargs.items():
            if key not in {field.name for field in fields(self)}:
                raise TypeError(f"Неочікуваний параметр конфігурації '{key}'.")
            setattr(self, key, value)

    # Ідентифікація станції та API
    station_id: str = ""
    api_base_url: str = ""
    hardware_mode: str = "real"

    # Апаратні параметри I2C (Raspberry Pi 5)
    i2c_bus: int = 1
    vl53l0x_acaptured_photosddress: int = 0x29
    bh1750_address: int = 0x23

    # Калібрування датчиків
    distance_offset_cm: float = 0.0
    lux_scale_factor: float = 1.0
    lux_tolerance_ratio: float = 0.25  # ±25 %, узгоджено із сервером

    # Параметри серії вимірів і фільтрації
    burst_samples: int = 7
    sample_interval_sec: float = 0.12
    mad_z_threshold: float = 3.5

    # Пороги перевірки якості зображення (локальний шлюз)
    min_sharpness: float = 80.0
    min_luma: float = 40.0
    max_luma: float = 225.0
    max_clipped_ratio: float = 0.10

    # Камера та сховище
    camera_width: int = 1280
    camera_height: int = 720
    storage_dir: str = "iot_data"

    # Синхронізація та повтори
    sync_interval_sec: int = 30
    retry_base_sec: float = 5.0
    retry_max_sec: float = 300.0
    request_timeout_sec: float = 20.0

    def normalized_base_url(self) -> str:
        return self.api_base_url.rstrip("/")

    def storage_path(self) -> Path:
        return Path(self.storage_dir)


def validate_config(cfg: StationConfig) -> None:
    parsed = urlparse(cfg.api_base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("api_base_url має бути дійсною адресою http:// або https://.")
    if cfg.hardware_mode not in ALLOWED_HARDWARE_MODES:
        raise ValueError(f"hardware_mode має бути одним із: {sorted(ALLOWED_HARDWARE_MODES)}.")
    if cfg.i2c_bus < 0:
        raise ValueError("i2c_bus не може бути від’ємним.")
    for name, addr in (("vl53l0x_address", cfg.vl53l0x_address), ("bh1750_address", cfg.bh1750_address)):
        if not (0x03 <= addr <= 0x77):
            raise ValueError(f"{name} ({hex(addr)}) виходить за межі 7-бітної адреси I2C.")
    if cfg.lux_scale_factor <= 0:
        raise ValueError("lux_scale_factor має бути більшим за 0.")
    if not (0.0 < cfg.lux_tolerance_ratio <= 1.0):
        raise ValueError("lux_tolerance_ratio має належати інтервалу (0, 1].")
    if cfg.burst_samples < 3:
        raise ValueError("burst_samples має бути щонайменше 3 для робастної фільтрації.")
    if cfg.sample_interval_sec < 0:
        raise ValueError("sample_interval_sec не може бути від’ємним.")
    if cfg.mad_z_threshold <= 0:
        raise ValueError("mad_z_threshold має бути більшим за 0.")
    if cfg.min_sharpness < 0:
        raise ValueError("min_sharpness не може бути від’ємним.")
    if not (0.0 <= cfg.min_luma < cfg.max_luma <= 255.0):
        raise ValueError("Потрібно дотримуватися 0 <= min_luma < max_luma <= 255.")
    if not (0.0 < cfg.max_clipped_ratio <= 1.0):
        raise ValueError("max_clipped_ratio має належати інтервалу (0, 1].")
    if cfg.camera_width < 320 or cfg.camera_height < 240:
        raise ValueError("Роздільна здатність камери замала (мінімум 320x240).")
    if cfg.sync_interval_sec < 5:
        raise ValueError("sync_interval_sec має бути щонайменше 5 с.")
    if cfg.retry_base_sec <= 0 or cfg.retry_max_sec < cfg.retry_base_sec:
        raise ValueError("Потрібно дотримуватися 0 < retry_base_sec <= retry_max_sec.")
    if cfg.request_timeout_sec <= 0:
        raise ValueError("request_timeout_sec має бути більшим за 0.")


def _atomic_write_json(path: Path, payload: dict[str, Any], private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, path)
    if private and os.name == "posix":
        os.chmod(path, 0o600)


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> StationConfig:
    station_id = decouple_config("STATION_NAME", default="")
    api_base_url = decouple_config("API_URL", default="")
    
    if not path.exists():    
        cfg = StationConfig(station_id, api_base_url)
        save_config(cfg, path)
        return cfg

    raw = json.loads(path.read_text(encoding="utf-8"))
    allowed = {f.name for f in fields(StationConfig)}
    filtered = {k: v for k, v in raw.items() if k in allowed}
    filtered.setdefault("station_id", station_id)
    filtered.setdefault("api_base_url", api_base_url)
    cfg = StationConfig(**filtered)
    validate_config(cfg)
    return cfg


def save_config(cfg: StationConfig, path: Path = DEFAULT_CONFIG_PATH) -> None:
    validate_config(cfg)
    _atomic_write_json(path, asdict(cfg), private=False)


def update_config_value(cfg: StationConfig, key: str, raw_value: str) -> StationConfig:
    field_map = {f.name: f for f in fields(StationConfig)}
    if key not in field_map:
        raise KeyError(f"Невідомий параметр '{key}'. Доступні: {', '.join(sorted(field_map))}")

    current = getattr(cfg, key)
    if isinstance(current, int):
        parsed_value: Any = int(raw_value, 0)
    elif isinstance(current, float):
        parsed_value = float(raw_value)
    else:
        parsed_value = raw_value.strip()

    data = asdict(cfg)
    data[key] = parsed_value
    updated = StationConfig(**data)
    validate_config(updated)
    return updated


def load_tokens(path: Path = DEFAULT_TOKENS_PATH) -> dict[str, str]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "access": str(data.get("access", "")),
        "refresh": str(data.get("refresh", "")),
    }


def save_tokens(access: str, refresh: str, path: Path = DEFAULT_TOKENS_PATH) -> None:
    _atomic_write_json(path, {"access": access, "refresh": refresh}, private=True)