from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH, DEFAULT_TOKENS_PATH, StationConfig, load_config, save_config, update_config_value
from .hardware import StationHardware
from .preview import show_capture_preview
from .service import StationService


def _parse_photo_overrides(entries: list[str] | None) -> dict[int, Path]:
    mapping: dict[int, Path] = {}
    for item in entries or []:
        if "=" not in item:
            raise ValueError(f"Невірний формат --photo '{item}'. Очікується ID=шлях_до_файлу.")
        angle_str, path_str = item.split("=", 1)
        mapping[int(angle_str)] = Path(path_str)
    return mapping

def _make_before_capture_handler(cfg: StationConfig):
    def _on_before_capture(
        hw: StationHardware,
        angle_id: int,
        angle_name: str,
        idx: int,
        total: int,
        target_distance: float,
        target_lux: int,
        tolerance_margin_cm: float,
    ) -> None:
        shown = show_capture_preview(
            hw,
            cfg,
            angle_id=angle_id,
            angle_name=angle_name,
            idx=idx,
            total=total,
            target_distance_cm=target_distance,
            target_lux=target_lux,
            tolerance_margin_cm=tolerance_margin_cm,
        )
        if not shown:
            input(
                f"\n[{idx}/{total}] Ракурс #{angle_id} ({angle_name}) | "
                f"ціль: {target_distance:.2f} см, {target_lux} лк"
            )

    return _on_before_capture

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deltaframe-iot",
        description="IoT-клієнт станції DeltaFrame (Raspberry Pi 5 / Mock-режим).",
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--tokens", type=Path, default=DEFAULT_TOKENS_PATH)
    parser.add_argument("--mock", action="store_true", help="Примусово ввімкнути імітацію датчиків.")

    sub = parser.add_subparsers(dest="command", required=True)

    # config
    p_cfg = sub.add_parser("config", help="Перегляд і зміна параметрів станції.")
    cfg_sub = p_cfg.add_subparsers(dest="config_action", required=True)
    cfg_sub.add_parser("show", help="Показати поточну конфігурацію.")
    p_set = cfg_sub.add_parser("set", help="Оновити значення параметра.")
    p_set.add_argument("key")
    p_set.add_argument("value")

    # calibration
    p_cd = sub.add_parser("calibrate-distance", help="Калібрування зміщення далекоміра VL53L0X.")
    p_cd.add_argument("--known-cm", type=float, required=True)
    p_cl = sub.add_parser("calibrate-lux", help="Калібрування коефіцієнта люксметра BH1750.")
    p_cl.add_argument("--reference-lux", type=float, required=True)

    # login
    p_login = sub.add_parser("login", help="Автентифікація JWT та збереження токенів.")
    p_login.add_argument("--username", required=True)

    # capture
    p_cap = sub.add_parser("capture", help="Провести сесію видачі або повернення.")
    p_cap.add_argument("--qr", required=True, help="QR-код інструменту (DF-XXXXXXXX).")
    p_cap.add_argument("--type", dest="session_type", choices=["ISSUANCE", "RETURN"], required=True)
    p_cap.add_argument("--worker-id", type=int, default=None)
    p_cap.add_argument("--offline", action="store_true", help="Лише локальний кеш і буфер без негайного sync.")
    p_cap.add_argument("--force", action="store_true", help="Зберегти кадр навіть при відхиленні телеметрії.")
    p_cap.add_argument("--bad-lux", action="store_true", help="Імітувати занижену освітленість у mock-режимі.")
    p_cap.add_argument(
        "--photo",
        action="append",
        help="Підставити локальне фото для ракурсу в mock-режимі (формат: 7=before.jpg).",
    )

    # sync
    p_sync = sub.add_parser("sync", help="Вивантажити чергу SQLite через batch-sync.")
    p_sync.add_argument("--loop", action="store_true", help="Працювати безперервно за інтервалом.")

    # status
    p_st = sub.add_parser("status", help="Стан черги, конфігурації та зсув годинника.")
    p_st.add_argument("--offline", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    if args.command == "config":
        if args.config_action == "show":
            print(json.dumps(asdict(cfg), indent=2, ensure_ascii=False))
            return 0
        updated = update_config_value(cfg, args.key, args.value)
        save_config(updated, args.config)
        print(f"Оновлено: {args.key} = {getattr(updated, args.key)}")
        return 0

    svc = StationService(
        cfg,
        config_path=args.config,
        tokens_path=args.tokens,
        force_mock=args.mock,
    )

    if args.command == "calibrate-distance":
        res = svc.calibrate_distance(args.known_cm)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "calibrate-lux":
        res = svc.calibrate_lux(args.reference_lux)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "login":
        password = os.environ.get("DF_PASSWORD") or getpass.getpass("Пароль: ")
        svc.api.login(args.username, password)
        print(f"Успішний вхід. Токени збережено у {args.tokens}")
        return 0

    if args.command == "capture":
        tool = svc.resolve_tool(args.qr, offline=args.offline)
        photo_map = _parse_photo_overrides(args.photo)
        result = svc.run_inspection_session(
            tool=tool,
            session_type=args.session_type,
            worker_id=args.worker_id,
            mock_image_map=photo_map,
            simulate_bad_lux=args.bad_lux,
            force_capture=args.force,
            auto_sync=not args.offline,
            on_before_capture=_make_before_capture_handler(cfg),
        )
        print(f"\nСесія сформована: {result['session_id']}")
        for rep in result["angles"]:
            ev = rep["evaluation"]
            df = rep["distance_filtered"]
            lf = rep["lux_filtered"]
            iq = rep["image_quality"]
            print(
                f"  Ракурс {rep['angle_id']} ({rep['angle_name']}):\n"
                f"    Відстань: {ev.distance_cm:.2f} см (викидів відсіяно: {len(df.outliers)}, σ={df.std})\n"
                f"    Освітленість: {ev.lux} лк (викидів відсіяно: {len(lf.outliers)}, σ={lf.std})\n"
                f"    valid={ev.is_telemetry_valid} | якість Q={ev.quality_score:.3f} | різкість={iq.sharpness:.1f}"
            )
            for hint in ev.hints:
                print(f"    -> Підказка: {hint}")
        if result["sync_summary"] is not None:
            print("\nСинхронізація:", json.dumps(result["sync_summary"], indent=2, ensure_ascii=False))
        else:
            print("\nСесію збережено в офлайн-черзі SQLite (команда `sync` для відправлення).")
        return 0

    if args.command == "sync":
        if not args.loop:
            print(json.dumps(svc.flush_queue(), indent=2, ensure_ascii=False))
            return 0
        print(f"Запущено фоновий цикл синхронізації (кожні {cfg.sync_interval_sec} с)...")
        try:
            while True:
                summary = svc.flush_queue()
                if summary["checked"] > 0:
                    print(json.dumps(summary, ensure_ascii=False))
                time.sleep(cfg.sync_interval_sec)
        except KeyboardInterrupt:
            print("Синхронізацію зупинено.")
            return 0

    if args.command == "status":
        print(json.dumps(svc.get_status(check_server=not args.offline), indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())