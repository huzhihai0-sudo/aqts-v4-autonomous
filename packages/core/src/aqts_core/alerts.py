"""AQTS v4 Telegram Alert Dispatcher (Task 4).

Single-channel Telegram Bot API alerting with:
  - Strict outbound message sanitization (strips keys/tokens, account IDs, full monetary amounts).
  - Automatic retries on transient failures (never silently switches channels).
  - Immutable audit log recording on delivery failure (and optional delivery confirmation).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class AuditSinkProtocol(Protocol):
    def append_event(
        self,
        event_type: str,
        actor: str,
        payload: dict[str, Any],
        severity: str = "INFO",
    ) -> str: ...


class AlertDispatcherProtocol(Protocol):
    def send_alert(
        self,
        *,
        event_type: str,
        severity: str,
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> AlertDeliveryResult: ...


@dataclass(frozen=True)
class AlertDeliveryResult:
    delivered: bool
    channel: str
    attempts: int
    sanitized_text: str
    error: str | None = None
    audit_id: str | None = None


# Patterns to strip sensitive information before outbound dispatch or audit logging.
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Telegram bot token in URL or text (e.g., bot123456:ABC-DEF...)
    (re.compile(r"\bbot\d{6,}:[A-Za-z0-9_-]{16,}\b"), "bot[REDACTED_TOKEN]"),
    (re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{20,}\b"), "[REDACTED_TOKEN]"),
    # Generic key/secret/token key-value pairs
    (
        re.compile(
            r"(?i)\b(api[_-]?key|app[_-]?key|app[_-]?secret|access[_-]?token|secret|token|password|bearer)\s*[:=]\s*['\"]?[^\s,'\";}]+['\"]?"
        ),
        r"\1=[REDACTED_SECRET]",
    ),
    (re.compile(r"\b(sk|pk|ghp|gho|xoxb|xoxp)-[A-Za-z0-9_-]{10,}\b"), "[REDACTED_SECRET]"),
    # Longbridge / broker account IDs
    (re.compile(r"\blb_(?:papertrading|cash|margin)[A-Za-z0-9_*:-]*\b", re.IGNORECASE), "[REDACTED_ACCOUNT]"),
    (
        re.compile(r"(?i)\b(account[_-]?id|acct[_-]?id|account[_-]?no)\s*[:=]\s*['\"]?[^\s,'\";}]+['\"]?"),
        r"\1=[REDACTED_ACCOUNT]",
    ),
    # Full monetary / portfolio / position amounts (USD/HKD/CNY/$ and labeled NAV/cash/MV/notional)
    (
        re.compile(
            r"(?i)\b(nav|account_nav|available_cash|cash|market_value|position_value|symbol_mv|total_mv|equity|balance|notional|pnl_amount)\s*[:=]\s*[$€£¥]?\s*-?\d[\d,]*(?:\.\d+)?"
        ),
        r"\1=[REDACTED_AMOUNT]",
    ),
    (re.compile(r"(?:USD|HKD|CNY|RMB|SGD)\s*-?\d[\d,]*(?:\.\d+)?", re.IGNORECASE), "[REDACTED_AMOUNT]"),
    (re.compile(r"[$€£¥]\s*-?\d[\d,]*(?:\.\d+)?"), "[REDACTED_AMOUNT]"),
)

_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "app_key",
        "app_secret",
        "access_token",
        "token",
        "secret",
        "password",
        "bot_token",
        "account_id",
        "masked_account_id",
        "account_nav",
        "nav",
        "available_cash",
        "cash",
        "market_value",
        "position_value",
        "current_symbol_mv",
        "current_total_long_mv",
        "current_total_short_mv",
        "notional",
        "order_value",
        "balance",
        "equity",
    }
)


def sanitize_alert_message(text: str, *, extra_secrets: tuple[str, ...] = ()) -> str:
    """Redact API keys, tokens, account IDs, and full portfolio/position dollar amounts."""
    out = str(text or "")
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "[REDACTED_SECRET]")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    # Collapse excess whitespace while keeping newlines readable
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in out.splitlines()]
    return "\n".join(ln for ln in lines if ln)[:1500]


def sanitize_alert_metadata(metadata: dict[str, Any] | None) -> dict[str, str]:
    """Return a safe key-value dict with sensitive fields dropped/redacted."""
    if not metadata:
        return {}
    clean: dict[str, str] = {}
    for k, v in metadata.items():
        lk = str(k).strip().lower()
        if lk in _SENSITIVE_KEYS or any(
            bad in lk for bad in ("token", "secret", "password", "api_key", "account_id")
        ):
            continue
        if any(bad in lk for bad in ("nav", "cash", "_mv", "notional", "balance", "equity", "amount")):
            clean[str(k)] = "[REDACTED_AMOUNT]"
            continue
        clean[str(k)] = sanitize_alert_message(str(v))
    return clean


def _default_telegram_http_post(url: str, payload: dict[str, Any], timeout_sec: float) -> tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        return int(exc.code), err_body


class TelegramAlertDispatcher:
    """Single-channel Telegram Bot API alert dispatcher with retry + audit logging."""

    def __init__(
        self,
        *,
        bot_token: str | None = None,
        chat_id: str | None = None,
        audit_store: AuditSinkProtocol | None = None,
        max_retries: int = 3,
        retry_backoff_sec: float = 0.5,
        timeout_sec: float = 8.0,
        http_post: Callable[[str, dict[str, Any], float], tuple[int, str]] | None = None,
    ) -> None:
        self._bot_token = (
            bot_token if bot_token is not None else os.environ.get("TELEGRAM_BOT_TOKEN", "")
        ).strip()
        self._chat_id = (
            chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "")
        ).strip()
        self._audit_store = audit_store
        self._max_retries = max(1, int(max_retries))
        self._retry_backoff_sec = max(0.0, float(retry_backoff_sec))
        self._timeout_sec = max(1.0, float(timeout_sec))
        self._http_post = http_post or _default_telegram_http_post

    @property
    def is_configured(self) -> bool:
        return bool(self._bot_token and self._chat_id)

    def _scrub_error(self, err: str) -> str:
        secrets = tuple(s for s in (self._bot_token, self._chat_id) if s)
        return sanitize_alert_message(err, extra_secrets=secrets)

    def format_message(
        self,
        *,
        event_type: str,
        severity: str,
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        secrets = tuple(s for s in (self._bot_token, self._chat_id) if s)
        safe_event = sanitize_alert_message(event_type, extra_secrets=secrets)
        safe_sev = sanitize_alert_message(severity, extra_secrets=secrets).upper()
        safe_summary = sanitize_alert_message(summary, extra_secrets=secrets)
        safe_meta = sanitize_alert_metadata(metadata)
        lines = [f"[AQTS PAPER {safe_sev}] {safe_event}", safe_summary]
        for k, v in safe_meta.items():
            lines.append(f"- {k}: {v}")
        return sanitize_alert_message("\n".join(lines), extra_secrets=secrets)

    def send_alert(
        self,
        *,
        event_type: str,
        severity: str = "ALERT",
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> AlertDeliveryResult:
        text = self.format_message(
            event_type=event_type,
            severity=severity,
            summary=summary,
            metadata=metadata,
        )

        if not self.is_configured:
            err = "TELEGRAM_NOT_CONFIGURED: missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"
            audit_id = self._log_failure(event_type=event_type, attempts=0, error=err, text=text)
            return AlertDeliveryResult(
                delivered=False,
                channel="telegram",
                attempts=0,
                sanitized_text=text,
                error=err,
                audit_id=audit_id,
            )

        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }

        last_err = ""
        attempts = 0
        for attempt in range(1, self._max_retries + 1):
            attempts = attempt
            try:
                status, body = self._http_post(url, payload, self._timeout_sec)
                if 200 <= status < 300:
                    ok_flag = True
                    try:
                        parsed = json.loads(body) if body else {}
                        if isinstance(parsed, dict) and parsed.get("ok") is False:
                            ok_flag = False
                            last_err = self._scrub_error(f"Telegram API ok=false: {parsed.get('description', body)}")
                    except json.JSONDecodeError:
                        pass
                    if ok_flag:
                        audit_id = self._log_success(event_type=event_type, attempts=attempts)
                        return AlertDeliveryResult(
                            delivered=True,
                            channel="telegram",
                            attempts=attempts,
                            sanitized_text=text,
                            error=None,
                            audit_id=audit_id,
                        )
                else:
                    last_err = self._scrub_error(f"HTTP {status}: {body[:200]}")
            except Exception as exc:
                last_err = self._scrub_error(f"{type(exc).__name__}: {exc}")

            if attempt < self._max_retries and self._retry_backoff_sec > 0:
                time.sleep(self._retry_backoff_sec * attempt)

        audit_id = self._log_failure(event_type=event_type, attempts=attempts, error=last_err, text=text)
        return AlertDeliveryResult(
            delivered=False,
            channel="telegram",
            attempts=attempts,
            sanitized_text=text,
            error=last_err,
            audit_id=audit_id,
        )

    def _log_success(self, *, event_type: str, attempts: int) -> str | None:
        if self._audit_store is None:
            return None
        return self._audit_store.append_event(
            event_type="ALERT_DELIVERED",
            actor="telegram_alert_dispatcher",
            severity="INFO",
            payload={
                "channel": "telegram",
                "source_event_type": event_type,
                "attempts": attempts,
            },
        )

    def _log_failure(self, *, event_type: str, attempts: int, error: str, text: str) -> str | None:
        if self._audit_store is None:
            return None
        return self._audit_store.append_event(
            event_type="ALERT_DELIVERY_FAILED",
            actor="telegram_alert_dispatcher",
            severity="ALERT",
            payload={
                "channel": "telegram",
                "source_event_type": event_type,
                "attempts": attempts,
                "error": self._scrub_error(error),
                "sanitized_preview": text[:240],
            },
        )
