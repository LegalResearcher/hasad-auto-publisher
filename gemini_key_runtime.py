"""Durable Gemini key leasing/cooldown state backed by Supabase RPCs.

The module never sends raw Gemini key values to Supabase. Callers provide
stable SHA-256 fingerprints and keep the actual values in process memory.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import requests

log = logging.getLogger(__name__)

MIN_LEASE_SECONDS = 30
MAX_LEASE_SECONDS = 300
MODEL_429_COOLDOWN_THRESHOLD = 1
MODEL_COOLDOWN_SECONDS = 180 * 60


class GeminiKeyRuntime:
    def __init__(self, supabase_url: str, service_key: str, enabled: bool = True):
        self.url = (supabase_url or "").rstrip("/")
        self.service_key = service_key or ""
        self.enabled = bool(enabled and self.url and self.service_key)
        self.backend_healthy = self.enabled
        self.last_error: Optional[str] = None

    @staticmethod
    def key_id(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _rpc(self, name: str, payload: dict[str, Any]) -> Any:
        if not self.enabled:
            return None
        response = requests.post(
            f"{self.url}/rest/v1/rpc/{name}",
            headers={
                "apikey": self.service_key,
                "Authorization": f"Bearer {self.service_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=10,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"gemini_key_runtime_{name}_http_{response.status_code}")
        return response.json() if response.content else None

    def claim(self, key_values: list[str], lease_seconds: int, service_scope: str) -> Optional[dict[str, str]]:
        if not self.enabled:
            return None
        if lease_seconds < MIN_LEASE_SECONDS or lease_seconds > MAX_LEASE_SECONDS:
            raise ValueError("lease_seconds must be between 30 and 300")
        key_ids = [self.key_id(value) for value in key_values if value]
        try:
            data = self._rpc(
                "claim_gemini_key",
                {
                    "p_key_ids": key_ids,
                    "p_lease_seconds": lease_seconds,
                    "p_service": service_scope,
                },
            )
            self.backend_healthy = True
            self.last_error = None
            if isinstance(data, list) and data:
                row = data[0]
                return {
                    "key_id": str(row["key_id"]),
                    "lease_token": str(row["lease_token"]),
                }
            return None
        except Exception as exc:
            self.backend_healthy = False
            self.last_error = type(exc).__name__
            log.warning("Gemini key runtime unavailable; using bounded in-memory fallback (%s)", self.last_error)
            return None

    def release(
        self,
        key_id: str,
        lease_token: str,
        *,
        success: bool = False,
        status: Optional[int] = None,
        cooldown_seconds: int = 0,
        reason: Optional[str] = None,
        service_scope: Optional[str] = None,
        model: Optional[str] = None,
        error: Optional[str] = None,
    ) -> bool:
        if not self.enabled or not lease_token:
            return False
        try:
            self._rpc(
                "release_gemini_key",
                {
                    "p_key_id": key_id,
                    "p_lease_token": lease_token,
                    "p_success": success,
                    "p_status": status,
                    "p_cooldown_seconds": max(0, int(cooldown_seconds)),
                    "p_reason": (reason or "")[:120] or None,
                    "p_service": service_scope,
                    "p_model": model,
                    "p_error": (error or "")[:500] or None,
                },
            )
            self.backend_healthy = True
            return True
        except Exception as exc:
            self.backend_healthy = False
            self.last_error = type(exc).__name__
            log.warning("Could not persist Gemini key result; lease will expire naturally (%s)", self.last_error)
            return False

    # secret_name = key_id (SHA-256). Failures here never stop publishing.
    def model_cooldowns(self, secret_name: str) -> dict[str, str]:
        """{model_name: cooldown_until} still active (database clock)."""
        try:
            rows = self._rpc("get_gemini_model_cooldowns", {"p_secret_name": secret_name}) or []
            return {r["model_name"]: r["cooldown_until"] for r in rows}
        except Exception as exc:
            log.warning("Gemini model cooldown read failed (%s)", type(exc).__name__)
            return {}

    def record_model_429(self, secret_name: str, model_name: str) -> None:
        try:
            rows = self._rpc("record_gemini_model_429", {
                "p_secret_name": secret_name,
                "p_model_name": model_name,
                "p_threshold": MODEL_429_COOLDOWN_THRESHOLD,
                "p_cooldown_seconds": MODEL_COOLDOWN_SECONDS,
            })
            if rows and rows[0].get("cooldown_until"):
                log.warning(
                    "Gemini 429 secret_name=%s model_name=%s: cooldown %d min, moving to next model/key",
                    secret_name[:12], model_name, MODEL_COOLDOWN_SECONDS // 60,
                )
        except Exception as exc:
            log.warning("Gemini 429 record failed secret_name=%s model_name=%s (%s)",
                        secret_name[:12], model_name, type(exc).__name__)

    def record_model_success(self, secret_name: str, model_name: str) -> None:
        try:
            self._rpc("record_gemini_model_success",
                      {"p_secret_name": secret_name, "p_model_name": model_name})
        except Exception as exc:
            log.warning("Gemini success record failed secret_name=%s model_name=%s (%s)",
                        secret_name[:12], model_name, type(exc).__name__)

    @staticmethod
    def utc_now() -> str:
        return datetime.now(timezone.utc).isoformat()
