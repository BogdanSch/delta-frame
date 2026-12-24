from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from .config import DEFAULT_TOKENS_PATH, StationConfig, load_tokens, save_tokens

class ApiError(RuntimeError):
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self.payload = payload
        detail = payload.get("detail") if isinstance(payload, dict) else str(payload)
        super().__init__(f"HTTP {status_code}: {detail}")


class DeltaFrameApiClient:
    """REST-клієнт із JWT-автентифікацією та автоматичним оновленням access-токена."""

    def __init__(self, cfg: StationConfig, tokens_path: Path = DEFAULT_TOKENS_PATH) -> None:
        self.cfg = cfg
        self.tokens_path = tokens_path
        self.session = requests.Session()

    def _url(self, path: str) -> str:
        return f"{self.cfg.normalized_base_url()}{path}"

    def _parse_body(self, resp: requests.Response) -> Any:
        try:
            return resp.json()
        except ValueError:
            return resp.text

    def login(self, username: str, password: str) -> dict[str, str]:
        resp = self.session.post(
            self._url("/api/v1/auth/login/"),
            json={"username": username, "password": password},
            timeout=self.cfg.request_timeout_sec,
        )
        body = self._parse_body(resp)
        if not resp.ok:
            raise ApiError(resp.status_code, body)
        save_tokens(body["access"], body["refresh"], self.tokens_path)
        return body

    def refresh_access_token(self) -> str:
        tokens = load_tokens(self.tokens_path)
        refresh = tokens.get("refresh")
        if not refresh:
            raise ApiError(401, {"detail": "Refresh-токен відсутній. Виконайте команду login."})

        resp = self.session.post(
            self._url("/api/v1/auth/token/refresh/"),
            json={"refresh": refresh},
            timeout=self.cfg.request_timeout_sec,
        )
        body = self._parse_body(resp)
        if not resp.ok:
            raise ApiError(resp.status_code, body)
        new_access = body["access"]
        new_refresh = body.get("refresh", refresh)
        save_tokens(new_access, new_refresh, self.tokens_path)
        return new_access

    def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        retry_on_401: bool = True,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        req_headers = dict(headers or {})
        if auth:
            tokens = load_tokens(self.tokens_path)
            access = tokens.get("access")
            if not access:
                raise ApiError(401, {"detail": "Немає JWT-токена. Спочатку виконайте login."})
            req_headers["Authorization"] = f"Bearer {access}"

        resp = self.session.request(
            method,
            self._url(path),
            headers=req_headers,
            timeout=self.cfg.request_timeout_sec,
            **kwargs,
        )
        if resp.status_code == 401 and auth and retry_on_401:
            self.refresh_access_token()
            return self._request(
                method,
                path,
                auth=True,
                retry_on_401=False,
                headers=headers,
                **kwargs,
            )

        body = self._parse_body(resp)
        if not resp.ok:
            raise ApiError(resp.status_code, body)
        return body

    def get_tool_by_qr(self, qr_code: str) -> dict[str, Any]:
        safe_qr = quote(qr_code, safe="")
        return self._request("GET", f"/api/v1/tools/by-qr/{safe_qr}/")

    def get_sync_status(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/sync/status/")

    def batch_sync(
        self,
        manifest: dict[str, Any],
        file_pairs: list[tuple[str, Path]],
    ) -> dict[str, Any]:
        with ExitStack() as stack:
            files = {}
            for field_name, img_path in file_pairs:
                if not img_path.exists():
                    raise FileNotFoundError(f"Файл зображення відсутній у буфері: {img_path}")
                fh = stack.enter_context(img_path.open("rb"))
                mime = "image/png" if img_path.suffix.lower() == ".png" else "image/jpeg"
                files[field_name] = (img_path.name, fh, mime)

            return self._request(
                "POST",
                "/api/v1/sessions/batch-sync/",
                data={"manifest": json.dumps(manifest, ensure_ascii=False)},
                files=files,
            )