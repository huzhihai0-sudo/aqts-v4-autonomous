"""Encrypted Telegram Alert Configuration Store + Salted scrypt Operator Auth (Task 11).

Security model:
  - Bot token & chat_id persisted ONLY as Fernet (AES-128-CBC + HMAC-SHA256) ciphertext
    in <state_dir>/alert_config.enc (0o600).
  - Master key comes strictly from env AQTS_ALERT_CONFIG_MASTER_KEY (separate from disk file).
  - If master key is missing/rotated and ciphertext cannot be decrypted:
      * Automatic fallback to env TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID
      * Edge-triggered ALERT_CONFIG_DECRYPT_FAILED event logged + alerted
      * Persistent dashboard badge: "告警配置无法解密" (never silent!).
  - Configuration priority: settings_encrypted_file > env_fallback (explicit conflict banner).
  - Operator password verified using salted scrypt + hmac.compare_digest (never stored plaintext).

Host-compromise limitation:
  Fernet encryption protects against disk backup leaks, git commits, and unprivileged read access;
  an attacker with root or aqts process access can read both env master key and ciphertext.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from aqts_core.alerts import AuditSinkProtocol, TelegramAlertDispatcher

_DEFAULT_SCRYPT_N = 16384
_DEFAULT_SCRYPT_R = 8
_DEFAULT_SCRYPT_P = 1
_DEFAULT_SCRYPT_DKLEN = 32
_MIN_MASTER_KEY_LEN = 32


def hash_operator_password(
    password: str,
    *,
    salt: bytes | None = None,
    n: int = _DEFAULT_SCRYPT_N,
    r: int = _DEFAULT_SCRYPT_R,
    p: int = _DEFAULT_SCRYPT_P,
) -> str:
    """Hash operator password with random 16-byte salt using scrypt."""
    if not password:
        raise ValueError("Operator password cannot be empty.")
    s = salt if salt is not None else os.urandom(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=s,
        n=n,
        r=r,
        p=p,
        dklen=_DEFAULT_SCRYPT_DKLEN,
    )
    return f"scrypt${n}${r}${p}${s.hex()}${dk.hex()}"


def verify_operator_password(password: str, stored_hash: str) -> bool:
    """Constant-time salted scrypt verification (never raises on bad format)."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.strip().split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected_dk = bytes.fromhex(parts[5])
        actual_dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected_dk),
        )
        return hmac.compare_digest(actual_dk, expected_dk)
    except Exception:
        return False


def mask_secret_tail(val: str) -> str:
    """Mask any token or chat_id leaving only last 4 chars (or pure stars if short)."""
    clean = str(val or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "****"
    return f"****{clean[-4:]}"


def _derive_fernet_from_raw(raw_secret: str) -> Fernet | None:
    raw = str(raw_secret or "").strip()
    if not raw or len(raw) < _MIN_MASTER_KEY_LEN:
        return None
    # Try direct Fernet 32-byte urlsafe base64 key first
    try:
        raw_bytes = raw.encode("ascii")
        decoded = base64.urlsafe_b64decode(raw_bytes)
        if len(decoded) == 32:
            return Fernet(raw_bytes)
    except Exception:
        pass
    # Fallback: deterministic 32-byte SHA-256 key derivation from >=32-char passphrase
    key_bytes = base64.urlsafe_b64encode(hashlib.sha256(raw.encode("utf-8")).digest())
    return Fernet(key_bytes)


def _derive_fernet_from_env() -> Fernet | None:
    return _derive_fernet_from_raw(os.environ.get("AQTS_ALERT_CONFIG_MASTER_KEY", ""))


def validate_operator_password_hash_format(stored_hash: str) -> None:
    """Fail-closed validation of AQTS_OPERATOR_PASSWORD_HASH (never echoes hash content)."""
    parts = str(stored_hash or "").strip().split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        raise RuntimeError(
            "STARTUP_SECURITY_ENV_ERROR: AQTS_OPERATOR_PASSWORD_HASH is missing or invalid "
            "scrypt$<n>$<r>$<p>$<salt_hex>$<dk_hex> format."
        )
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected_dk = bytes.fromhex(parts[5])
        if n < 16384 or (n & (n - 1)) != 0 or r < 1 or p < 1 or len(salt) < 16 or len(expected_dk) < 32:
            raise ValueError("weak or out-of-range scrypt parameters")
        hashlib.scrypt(b"probe", salt=salt, n=n, r=r, p=p, dklen=len(expected_dk))
    except Exception as exc:
        raise RuntimeError(
            "STARTUP_SECURITY_ENV_ERROR: AQTS_OPERATOR_PASSWORD_HASH is missing or invalid "
            "scrypt$<n>$<r>$<p>$<salt_hex>$<dk_hex> format."
        ) from exc


def enforce_required_security_env_at_startup(env: Mapping[str, str] | None = None) -> None:
    """Fail-closed startup validation of the 4 required security environment variables."""
    src = os.environ if env is None else env
    signing_key = str(src.get("AQTS_GATEKEEPER_SIGNING_KEY", "") or "").strip()
    if len(signing_key) < 32:
        raise RuntimeError(
            "STARTUP_SECURITY_ENV_ERROR: AQTS_GATEKEEPER_SIGNING_KEY is missing or shorter than 32 characters."
        )
    master_key = str(src.get("AQTS_ALERT_CONFIG_MASTER_KEY", "") or "").strip()
    if len(master_key) < 32 or _derive_fernet_from_raw(master_key) is None:
        raise RuntimeError(
            "STARTUP_SECURITY_ENV_ERROR: AQTS_ALERT_CONFIG_MASTER_KEY is missing or shorter than 32 characters."
        )
    proxy_secret = str(src.get("AQTS_PROXY_SHARED_SECRET", "") or "").strip()
    if len(proxy_secret) < 16:
        raise RuntimeError(
            "STARTUP_SECURITY_ENV_ERROR: AQTS_PROXY_SHARED_SECRET is missing or shorter than 16 characters."
        )
    validate_operator_password_hash_format(str(src.get("AQTS_OPERATOR_PASSWORD_HASH", "") or ""))


def _atomic_write_0600(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class ResolvedAlertConfig:
    bot_token: str
    chat_id: str
    active_source: str  # "settings_encrypted_file" | "env_fallback" | "none"
    env_fallback_present: bool
    decrypt_failed: bool
    conflict_note: str
    settings_bot_token: str = ""
    settings_chat_id: str = ""


class EncryptedAlertConfigStore:
    """Fernet-encrypted Telegram alert config with env fallback, decrypt-failure alerting & 5-state health."""

    def __init__(
        self,
        *,
        state_dir: Path,
        audit_store: AuditSinkProtocol | None = None,
    ) -> None:
        self._state_dir = Path(state_dir)
        self._enc_path = self._state_dir / "alert_config.enc"
        self._meta_path = self._state_dir / "alert_health_meta.json"
        self._audit_store = audit_store
        self._decrypt_alerted = False

    def _read_meta(self) -> dict[str, Any]:
        if not self._meta_path.exists():
            return {
                "last_test_status": "never_tested",
                "last_test_at_utc": None,
                "last_test_error": None,
            }
        try:
            data = json.loads(self._meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "last_test_status": str(data.get("last_test_status") or "never_tested"),
                    "last_test_at_utc": data.get("last_test_at_utc"),
                    "last_test_error": data.get("last_test_error"),
                }
        except Exception:
            pass
        return {
            "last_test_status": "never_tested",
            "last_test_at_utc": None,
            "last_test_error": None,
        }

    def _write_meta(
        self,
        *,
        last_test_status: str,
        last_test_at_utc: str | None,
        last_test_error: str | None,
    ) -> None:
        payload = json.dumps(
            {
                "last_test_status": last_test_status,
                "last_test_at_utc": last_test_at_utc,
                "last_test_error": last_test_error,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        _atomic_write_0600(self._meta_path, payload)

    def _handle_decrypt_failure(self, reason: str, env_tok: str, env_cid: str) -> None:
        if self._decrypt_alerted:
            return
        self._decrypt_alerted = True
        audit_id: str | None = None
        if self._audit_store is not None:
            audit_id = self._audit_store.append_event(
                event_type="ALERT_CONFIG_DECRYPT_FAILED",
                actor="alert_config_store",
                severity="ALERT",
                payload={
                    "reason": reason,
                    "env_fallback_active": bool(env_tok and env_cid),
                },
            )
        if env_tok and env_cid:
            try:
                fallback_disp = TelegramAlertDispatcher(
                    bot_token=env_tok,
                    chat_id=env_cid,
                    audit_store=self._audit_store,
                    max_retries=2,
                    retry_backoff_sec=0.0,
                )
                fallback_disp.send_alert(
                    event_type="ALERT_CONFIG_DECRYPT_FAILED",
                    severity="ALERT",
                    summary="告警配置无法解密（主密钥缺失或已轮换），已自动回退至环境变量兜底通道！",
                    metadata={"reason": reason, "audit_id": audit_id or ""},
                )
            except Exception:
                pass

    def resolve(self) -> ResolvedAlertConfig:
        env_tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        env_cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        env_ok = bool(env_tok and env_cid)

        if self._enc_path.exists():
            fernet = _derive_fernet_from_env()
            if fernet is None:
                self._handle_decrypt_failure(
                    "AQTS_ALERT_CONFIG_MASTER_KEY missing or < 32 chars", env_tok, env_cid
                )
                return ResolvedAlertConfig(
                    bot_token=env_tok if env_ok else "",
                    chat_id=env_cid if env_ok else "",
                    active_source="env_fallback" if env_ok else "none",
                    env_fallback_present=env_ok,
                    decrypt_failed=True,
                    conflict_note="告警配置无法解密（主密钥缺失或无效），已回退环境变量兜底。"
                    if env_ok
                    else "告警配置无法解密（主密钥缺失或无效），且未配置环境变量兜底。",
                )
            try:
                raw_cipher = self._enc_path.read_bytes().strip()
                plaintext = fernet.decrypt(raw_cipher).decode("utf-8")
                obj = json.loads(plaintext)
                s_tok = str(obj.get("bot_token") or "").strip()
                s_cid = str(obj.get("chat_id") or "").strip()
                if s_tok and s_cid:
                    self._decrypt_alerted = False
                    return ResolvedAlertConfig(
                        bot_token=s_tok,
                        chat_id=s_cid,
                        active_source="settings_encrypted_file",
                        env_fallback_present=env_ok,
                        decrypt_failed=False,
                        conflict_note=(
                            "当前生效：设置页加密配置（优先于环境变量；清空设置页配置后自动回退）"
                            if env_ok
                            else "当前生效：设置页加密配置"
                        ),
                        settings_bot_token=s_tok,
                        settings_chat_id=s_cid,
                    )
            except (InvalidToken, ValueError, KeyError, json.JSONDecodeError) as exc:
                self._handle_decrypt_failure(f"Fernet decrypt failed: {type(exc).__name__}", env_tok, env_cid)
                return ResolvedAlertConfig(
                    bot_token=env_tok if env_ok else "",
                    chat_id=env_cid if env_ok else "",
                    active_source="env_fallback" if env_ok else "none",
                    env_fallback_present=env_ok,
                    decrypt_failed=True,
                    conflict_note="告警配置无法解密（主密钥与密文不匹配），已回退环境变量兜底。"
                    if env_ok
                    else "告警配置无法解密（主密钥与密文不匹配），且未配置环境变量兜底。",
                )

        if env_ok:
            return ResolvedAlertConfig(
                bot_token=env_tok,
                chat_id=env_cid,
                active_source="env_fallback",
                env_fallback_present=True,
                decrypt_failed=False,
                conflict_note="当前生效：环境变量兜底（设置页尚未覆盖）",
            )
        return ResolvedAlertConfig(
            bot_token="",
            chat_id="",
            active_source="none",
            env_fallback_present=False,
            decrypt_failed=False,
            conflict_note="未配置 Telegram 告警通道",
        )

    def save_encrypted(self, *, bot_token: str, chat_id: str) -> None:
        fernet = _derive_fernet_from_env()
        if fernet is None:
            raise RuntimeError(
                "AQTS_ALERT_CONFIG_MASTER_KEY is missing or shorter than 32 chars; "
                "refusing plaintext storage (fail-closed)."
            )
        clean_tok = bot_token.strip()
        clean_cid = chat_id.strip()
        if not clean_tok or not clean_cid:
            raise ValueError("bot_token and chat_id must both be non-empty.")
        payload = json.dumps({"bot_token": clean_tok, "chat_id": clean_cid}).encode("utf-8")
        cipher = fernet.encrypt(payload)
        _atomic_write_0600(self._enc_path, cipher)
        self._decrypt_alerted = False
        self._write_meta(
            last_test_status="never_tested",
            last_test_at_utc=None,
            last_test_error=None,
        )

    def record_test_result(self, *, ok: bool, error: str | None = None) -> None:
        now_iso = datetime.now(UTC).isoformat()
        self._write_meta(
            last_test_status="ok" if ok else "failed",
            last_test_at_utc=now_iso,
            last_test_error=None if ok else str(error or "Telegram delivery failed")[:200],
        )

    def build_dispatcher(self) -> TelegramAlertDispatcher:
        resolved = self.resolve()
        return TelegramAlertDispatcher(
            bot_token=resolved.bot_token,
            chat_id=resolved.chat_id,
            audit_store=self._audit_store,
        )

    def get_public_config(self) -> dict[str, Any]:
        resolved = self.resolve()
        meta = self._read_meta()
        last_status = meta["last_test_status"]

        if resolved.decrypt_failed:
            state = "decrypt_failed"
            label_zh = "告警配置无法解密"
        elif resolved.active_source == "none":
            state = "unconfigured"
            label_zh = "未配置"
        elif last_status == "never_tested":
            state = "never_tested"
            label_zh = "从未测试"
        elif last_status == "failed":
            state = "last_test_failed"
            label_zh = "最近一次测试失败"
        else:
            state = "ok"
            label_zh = "正常"

        return {
            "channel": "telegram",
            "state": state,
            "label_zh": label_zh,
            "configured": resolved.active_source != "none",
            "decrypt_failed": resolved.decrypt_failed,
            "active_source": resolved.active_source,
            "env_fallback_present": resolved.env_fallback_present,
            "conflict_note": resolved.conflict_note,
            "bot_token_masked": mask_secret_tail(resolved.bot_token),
            "chat_id_masked": mask_secret_tail(resolved.chat_id),
            "last_test_status": last_status,
            "last_test_at_utc": meta["last_test_at_utc"],
            "last_test_error": meta["last_test_error"],
        }


if __name__ == "__main__":
    p1 = getpass.getpass("Enter new AQTS operator password: ")
    p2 = getpass.getpass("Confirm AQTS operator password: ")
    if p1 != p2:
        raise SystemExit("Passwords do not match.")
    print(f"AQTS_OPERATOR_PASSWORD_HASH={hash_operator_password(p1)}")
