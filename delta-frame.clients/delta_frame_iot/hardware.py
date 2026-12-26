from __future__ import annotations

import random
import shutil
import time
from abc import ABC, abstractmethod
from pathlib import Path

import cv2
import numpy as np

from .config import StationConfig


class StationHardware(ABC):
    """Абстрактний інтерфейс апаратних модулів станції DeltaFrame."""

    @abstractmethod
    def read_distance_cm(self) -> float:
        raise NotImplementedError

    @abstractmethod
    def read_lux(self) -> float:
        raise NotImplementedError

    @abstractmethod
    def capture_image(self, output_path: Path, angle_name: str = "") -> Path:
        raise NotImplementedError

    @abstractmethod
    def preview_frame(self, angle_name: str = "") -> np.ndarray:
        """Повернути поточний BGR-кадр у пам’яті для попереднього перегляду."""
        raise NotImplementedError

    def set_mock_context(
        self,
        *,
        angle_id: int | None = None,
        target_distance_cm: float | None = None,
        target_lux: float | None = None,
        simulate_bad_lux: bool = False,
        override_image_path: Path | None = None,
    ) -> None:
        """Необов’язковий гачок для налаштування сценаріїв у режимі імітації."""
        return None

    def close(self) -> None:
        return None


class MockHardware(StationHardware):
    """Імітація VL53L0X, BH1750 та камери для розробки без фізичних датчиків."""

    def __init__(self, width: int = 1280, height: int = 720, inject_outlier: bool = True) -> None:
        self.width = width
        self.height = height
        self.inject_outlier = inject_outlier
        self._target_distance_cm = 30.0
        self._target_lux = 500.0
        self._angle_id: int | None = None
        self._simulate_bad_lux = False
        self._override_image_path: Path | None = None
        self._dist_calls = 0
        self._lux_calls = 0

    def set_mock_context(
        self,
        *,
        angle_id: int | None = None,
        target_distance_cm: float | None = None,
        target_lux: float | None = None,
        simulate_bad_lux: bool = False,
        override_image_path: Path | None = None,
    ) -> None:
        self._angle_id = angle_id
        if target_distance_cm is not None:
            self._target_distance_cm = target_distance_cm
        if target_lux is not None:
            self._target_lux = target_lux
        self._simulate_bad_lux = simulate_bad_lux
        self._override_image_path = override_image_path
        self._dist_calls = 0
        self._lux_calls = 0

    def read_distance_cm(self) -> float:
        self._dist_calls += 1
        # На 4-му замірі моделюємо паразитне відбиття лазера для перевірки MAD-фільтра
        if self.inject_outlier and self._dist_calls == 4:
            return round(self._target_distance_cm + 42.0, 2)
        return round(self._target_distance_cm + random.gauss(0.0, 0.25), 2)

    def read_lux(self) -> float:
        self._lux_calls += 1
        base = self._target_lux * 0.25 if self._simulate_bad_lux else self._target_lux
        if self.inject_outlier and self._lux_calls == 3:
            return round(base + 320.0, 1)
        return round(max(1.0, base + random.gauss(0.0, max(2.0, base * 0.015))), 1)

    def _render_mock_frame(self, angle_name: str = "") -> np.ndarray:
        if self._override_image_path is not None and self._override_image_path.exists():
            raw = np.fromfile(str(self._override_image_path), dtype=np.uint8)
            decoded = cv2.imdecode(raw, cv2.IMREAD_COLOR)
            if decoded is not None:
                return decoded

        # Генеруємо чіткий синтетичний кадр із контрастними краями (щоб тест різкості проходив)
        img = np.full((self.height, self.width, 3), 148, dtype=np.uint8)
        cx, cy = self.width // 2, self.height // 2
        cv2.rectangle(img, (cx - 220, cy - 160), (cx + 220, cy + 160), (42, 118, 92), -1)
        cv2.rectangle(img, (cx - 220, cy - 160), (cx + 220, cy + 160), (20, 48, 36), 4)
        cv2.circle(img, (cx, cy - 40), 55, (230, 235, 232), 3)
        label = f"DeltaFrame MOCK | Angle {self._angle_id or '-'} ({angle_name or 'N/A'})"
        cv2.putText(img, label, (cx - 280, cy + 215), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (25, 35, 30), 2)
        cv2.putText(
            img,
            f"target={self._target_distance_cm:.1f}cm  lux={self._target_lux:.0f}",
            (cx - 210, cy + 255),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            (40, 60, 50),
            2,
        )
        return img

    def preview_frame(self, angle_name: str = "") -> np.ndarray:
        return self._render_mock_frame(angle_name=angle_name)

    def capture_image(self, output_path: Path, angle_name: str = "") -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if self._override_image_path is not None and self._override_image_path.exists():
            shutil.copy2(self._override_image_path, output_path)
            return output_path

        img = self._render_mock_frame(angle_name=angle_name)
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            raise RuntimeError("Не вдалося закодувати синтетичний кадр у JPEG.")
        output_path.write_bytes(buf.tobytes())
        return output_path


class RaspberryPiHardware(StationHardware):
    """Робочий драйвер для Raspberry Pi 5: VL53L0X (I2C), BH1750 (I2C) і Picamera2."""

    BH1750_CONTINUOUS_HIGH_RES_MODE = 0x10
    VL53L0X_MIN_CM = 2.0
    VL53L0X_MAX_CM = 200.0

    def __init__(self, cfg: StationConfig) -> None:
        try:
            import adafruit_vl53l0x
            import board
            import busio
            from picamera2 import Picamera2
            from smbus2 import SMBus, i2c_msg
        except ImportError as exc:
            raise RuntimeError(
                "Не знайдено бібліотек Raspberry Pi (adafruit-circuitpython-vl53l0x, "
                "smbus2, picamera2). Використовуйте hardware_mode='mock' до під’єднання датчиків."
            ) from exc

        self._i2c_msg = i2c_msg
        self._bh1750_addr = cfg.bh1750_address

        i2c = busio.I2C(board.SCL, board.SDA)
        self._vl53 = adafruit_vl53l0x.VL53L0X(i2c, address=cfg.vl53l0x_address)

        self._bus = SMBus(cfg.i2c_bus)
        self._bus.write_byte(self._bh1750_addr, self.BH1750_CONTINUOUS_HIGH_RES_MODE)
        time.sleep(0.18)  # час першого вимірювання за специфікацією BH1750

        self._camera = Picamera2()
        still_cfg = self._camera.create_still_configuration(
            main={"size": (cfg.camera_width, cfg.camera_height)}
        )
        self._camera.configure(still_cfg)
        self._camera.start()
        time.sleep(0.4)  # стабілізація автоекспозиції

    def read_distance_cm(self) -> float:
        # VL53L0X повертає відстань у міліметрах (8190/8191 — поза межами діапазону)
        for _ in range(3):
            raw_mm = self._vl53.range
            cm = raw_mm / 10.0
            if self.VL53L0X_MIN_CM <= cm <= self.VL53L0X_MAX_CM:
                return round(cm, 2)
            time.sleep(0.05)
        raise RuntimeError("VL53L0X: об’єкт поза допустимим діапазоном вимірювання (2–200 см).")

    def read_lux(self) -> float:
        read_op = self._i2c_msg.read(self._bh1750_addr, 2)
        self._bus.i2c_rdwr(read_op)
        raw = list(read_op)
        lux = ((raw[0] << 8) | raw[1]) / 1.2
        return round(lux, 1)

    def preview_frame(self, angle_name: str = "") -> np.ndarray:
        frame = self._camera.capture_array()
        if frame.ndim == 3 and frame.shape[2] == 4:
            return cv2.cvtColor(frame, cv2.COLOR_RGBA2BGR)
        if frame.ndim == 3 and frame.shape[2] == 3:
            return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
        return frame

    def capture_image(self, output_path: Path, angle_name: str = "") -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        self._camera.capture_file(str(output_path))
        return output_path

    def close(self) -> None:
        try:
            self._camera.stop()
        except Exception:
            pass
        try:
            self._bus.close()
        except Exception:
            pass


def create_hardware(cfg: StationConfig, force_mock: bool = False) -> StationHardware:
    if force_mock or cfg.hardware_mode == "mock":
        return MockHardware(width=cfg.camera_width, height=cfg.camera_height)
    return RaspberryPiHardware(cfg)