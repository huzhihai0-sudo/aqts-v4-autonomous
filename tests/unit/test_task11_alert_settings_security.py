"""Task 11 Security & Negative Tests:
1. Scheme A: direct 127.0.0.1:8010 call without X-AQTS-Proxy-Secret rejected (403).
2. CSRF & Origin: missing X-AQTS-CSRF or cross-Origin rejected (403).
3. Scheme C: salted scrypt operator password + constant-time verify + 5-failure lockout (even valid password rejected during lockout).
4. Fernet ciphertext at rest + priority (settings > env fallback) + decrypt failure fallback & "告警配置无法解密" status + audit.
5. High-risk chat_id change sends warning to OLD target first + logs ALERT_TARGET_CHANGED.
6. Zero plaintext secret leakage across GET/PUT responses, errors, audit DB, and captured Python logs.
7. 5-state alert health badge transitions.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.alert_config_store import (
    EncryptedAlertConfigStore,
    hash_operator_password,
    verify_operator_password,
)
from aqts_core.alerts import TelegramAlertDispatcher
from aqts_core.runtime_mode import RuntimeMode
from aqts_risk.safety_foundation import ProtectedModuleViolationError, SafetyGatekeeper, _cli_main

_TEST_MASTER_KEY = Fernet.generate_key().decode("ascii")
_TEST_PROXY_SECRET = "ephemeral-unit-test-proxy-header-secret-xyz987"
_TEST_OPERATOR_PWD = "EphemUnitTestOperatorPwd!9988"
_TEST_BOT_TOKEN = "998877665:UNIT_TEST_SECRET_BOT_TOKEN_XYZ_UNIQUE"
_TEST_OLD_BOT_TOKEN = "112233445:UNIT_TEST_OLD_BOT_TOKEN_ABC_UNIQUE"


def _setup_env(monkeypatch: pytest.MonkeyPatch, *, master_key: str = _TEST_MASTER_KEY) -> str:
    pwd_hash = hash_operator_password(_TEST_OPERATOR_PWD)
    monkeypatch.setenv("AQTS_ALERT_CONFIG_MASTER_KEY", master_key)
    monkeypatch.setenv("AQTS_PROXY_SHARED_SECRET", _TEST_PROXY_SECRET)
    monkeypatch.setenv("AQTS_OPERATOR_PASSWORD_HASH", pwd_hash)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    return pwd_hash


def _valid_headers() -> dict[str, str]:
    return {
        "X-AQTS-CSRF": "1",
        "Origin": "https://aqts.quoriva.eu.cc",
        "X-AQTS-Proxy-Secret": _TEST_PROXY_SECRET,
    }


def test_task11_guards_reject_missing_proxy_secret_csrf_cross_origin_and_wrong_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(monkeypatch)
    app = create_app(state_dir=tmp_path / "state")
    client = TestClient(app)

    payload = {
        "bot_token": _TEST_BOT_TOKEN,
        "chat_id": "-1001122334455",
        "operator_password": _TEST_OPERATOR_PWD,
    }

    # 1) Missing CSRF header -> 403
    h_no_csrf = {k: v for k, v in _valid_headers().items() if k != "X-AQTS-CSRF"}
    assert client.put("/api/v4/safety/alerts/config", json=payload, headers=h_no_csrf).status_code == 403

    # 2) Cross-Origin -> 403
    h_bad_origin = {**_valid_headers(), "Origin": "https://evil-attacker.example"}
    assert client.put("/api/v4/safety/alerts/config", json=payload, headers=h_bad_origin).status_code == 403

    # 3) Missing X-AQTS-Proxy-Secret (direct 127.0.0.1:8010 bypass attempt) -> 403 + audit
    h_no_proxy = {k: v for k, v in _valid_headers().items() if k != "X-AQTS-Proxy-Secret"}
    r_direct = client.put("/api/v4/safety/alerts/config", json=payload, headers=h_no_proxy)
    assert r_direct.status_code == 403
    assert "反向代理内部鉴权头" in r_direct.json()["detail"]

    # 4) Wrong X-AQTS-Proxy-Secret -> 403
    h_bad_proxy = {**_valid_headers(), "X-AQTS-Proxy-Secret": "wrong-proxy-secret"}
    assert client.put("/api/v4/safety/alerts/config", json=payload, headers=h_bad_proxy).status_code == 403

    # 5) Valid proxy secret & CSRF, wrong operator password -> 403 + OPERATOR_AUTH_FAILED
    r_bad_pwd = client.put(
        "/api/v4/safety/alerts/config",
        json={**payload, "operator_password": "wrong-password"},
        headers=_valid_headers(),
    )
    assert r_bad_pwd.status_code == 403
    aud = client.get("/api/v4/safety/audit?severity=ALERT").json()
    ev_types = [e["event_type"] for e in aud["events"]]
    assert "ALERT_CONFIG_DIRECT_ACCESS_BLOCKED" in ev_types
    assert "OPERATOR_AUTH_FAILED" in ev_types


def test_task11_scrypt_lockout_blocks_even_correct_password_during_lockout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(monkeypatch)
    assert verify_operator_password(_TEST_OPERATOR_PWD, hash_operator_password(_TEST_OPERATOR_PWD)) is True
    assert verify_operator_password("wrong", hash_operator_password(_TEST_OPERATOR_PWD)) is False

    app = create_app(state_dir=tmp_path / "state_lock")
    client = TestClient(app)

    # 5 consecutive wrong passwords trigger 15-min lockout (default max_failures=5)
    for i in range(5):
        r = client.put(
            "/api/v4/safety/alerts/config",
            json={
                "bot_token": _TEST_BOT_TOKEN,
                "chat_id": "-1001122334455",
                "operator_password": f"bad-pwd-{i}",
            },
            headers=_valid_headers(),
        )
        assert r.status_code == 403

    # 6th attempt using the REAL, CORRECT operator password MUST STILL BE REJECTED during lockout!
    r_locked = client.put(
        "/api/v4/safety/alerts/config",
        json={
            "bot_token": _TEST_BOT_TOKEN,
            "chat_id": "-1001122334455",
            "operator_password": _TEST_OPERATOR_PWD,
        },
        headers=_valid_headers(),
    )
    assert r_locked.status_code == 403
    assert "已锁定" in r_locked.json()["detail"]

    aud = client.get("/api/v4/safety/audit?severity=ALERT").json()
    ev_types = [e["event_type"] for e in aud["events"]]
    assert "OPERATOR_AUTH_LOCKOUT_TRIGGERED" in ev_types
    assert "OPERATOR_AUTH_LOCKED_REJECT" in ev_types


def test_task11_fernet_encryption_priority_zero_secret_leak_and_5_state_transitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _setup_env(monkeypatch)
    state_dir = tmp_path / "state_enc"
    app = create_app(state_dir=state_dir)
    client = TestClient(app)

    # State 1: unconfigured ("未配置")
    st0 = client.get("/api/v4/safety/status").json()["alert_health"]
    assert st0["state"] == "unconfigured"
    assert st0["label_zh"] == "未配置"

    # Save via settings page -> Fernet ciphertext on disk, NEVER plaintext
    r_save = client.put(
        "/api/v4/safety/alerts/config",
        json={
            "bot_token": _TEST_BOT_TOKEN,
            "chat_id": "-1001122334455",
            "operator_password": _TEST_OPERATOR_PWD,
        },
        headers=_valid_headers(),
    )
    assert r_save.status_code == 200
    enc_bytes = (state_dir / "alert_config.enc").read_bytes()
    assert _TEST_BOT_TOKEN.encode("utf-8") not in enc_bytes
    assert b"-1001122334455" not in enc_bytes
    assert _TEST_MASTER_KEY.encode("utf-8") not in enc_bytes

    # State 2: never_tested ("从未测试")
    cfg1 = client.get("/api/v4/safety/alerts/config").json()
    assert cfg1["state"] == "never_tested"
    assert cfg1["label_zh"] == "从未测试"
    assert cfg1["active_source"] == "settings_encrypted_file"
    assert cfg1["bot_token_masked"] == "****NIQUE" or cfg1["bot_token_masked"].startswith("****")
    assert _TEST_BOT_TOKEN not in r_save.text

    # Also test priority: when env vars are added, settings file still takes precedence with conflict_note
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", _TEST_OLD_BOT_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100999000111")
    cfg_prio = client.get("/api/v4/safety/alerts/config").json()
    assert cfg_prio["active_source"] == "settings_encrypted_file"
    assert cfg_prio["env_fallback_present"] is True
    assert "优先于环境变量" in cfg_prio["conflict_note"]

    # State 3: test fails -> last_test_failed ("最近一次测试失败")
    def _fail_post(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        return 502, "simulated network failure"

    monkeypatch.setattr(TelegramAlertDispatcher, "_http_post", staticmethod(_fail_post), raising=False)
    # Monkeypatch _default_telegram_http_post used inside TelegramAlertDispatcher
    monkeypatch.setattr("aqts_core.alerts._default_telegram_http_post", _fail_post)
    r_test_fail = client.post(
        "/api/v4/safety/alerts/test",
        json={"operator_password": _TEST_OPERATOR_PWD},
        headers=_valid_headers(),
    )
    assert r_test_fail.status_code == 200
    assert r_test_fail.json()["delivered"] is False
    st_fail = client.get("/api/v4/safety/status").json()["alert_health"]
    assert st_fail["state"] == "last_test_failed"
    assert st_fail["label_zh"] == "最近一次测试失败"

    # State 4: test succeeds -> ok ("正常")
    sent_targets: list[str] = []

    def _ok_post(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        sent_targets.append(f"{url}|{payload.get('chat_id')}|{payload.get('text')}")
        return 200, '{"ok": true}'

    monkeypatch.setattr("aqts_core.alerts._default_telegram_http_post", _ok_post)
    r_test_ok = client.post(
        "/api/v4/safety/alerts/test",
        json={"operator_password": _TEST_OPERATOR_PWD},
        headers=_valid_headers(),
    )
    assert r_test_ok.status_code == 200
    assert r_test_ok.json()["delivered"] is True
    st_ok = client.get("/api/v4/safety/status").json()["alert_health"]
    assert st_ok["state"] == "ok"
    assert st_ok["label_zh"] == "正常"

    # Modify chat_id -> MUST notify OLD chat_id first and log ALERT_TARGET_CHANGED
    r_chg = client.put(
        "/api/v4/safety/alerts/config",
        json={
            "bot_token": "",
            "chat_id": "-100777888999",
            "operator_password": _TEST_OPERATOR_PWD,
        },
        headers=_valid_headers(),
    )
    assert r_chg.status_code == 200
    assert any("-1001122334455" in t and "告警接收目标已被修改" in t for t in sent_targets)

    # Zero-secret-leak assertion across logs, API responses, and raw SQLite DB
    aud_resp = client.get("/api/v4/safety/audit?limit=200")
    status_resp = client.get("/api/v4/safety/status")
    raw_db_text = ""
    with sqlite3.connect(str(state_dir / "safety_audit_v4.db")) as conn:
        raw_db_text = "\n".join(str(r) for r in conn.execute("SELECT * FROM immutable_audit_log").fetchall())

    combined_surface = "\n".join(
        [
            caplog.text,
            r_save.text,
            aud_resp.text,
            status_resp.text,
            r_test_fail.text,
            r_test_ok.text,
            r_chg.text,
            raw_db_text,
        ]
    )
    assert _TEST_BOT_TOKEN not in combined_surface
    assert _TEST_OPERATOR_PWD not in combined_surface
    assert _TEST_PROXY_SECRET not in combined_surface
    assert _TEST_MASTER_KEY not in combined_surface


def test_task11_decrypt_failure_falls_back_to_env_writes_alert_and_shows_badge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(monkeypatch)
    state_dir = tmp_path / "state_dec_fail"
    sent_fallback: list[str] = []

    def _ok_post(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        sent_fallback.append(f"{url}|{payload.get('chat_id')}|{payload.get('text')}")
        return 200, '{"ok": true}'

    monkeypatch.setattr("aqts_core.alerts._default_telegram_http_post", _ok_post)

    # Save encrypted config with key #1
    from aqts_risk.safety_foundation import ImmutableAuditStore

    audit = ImmutableAuditStore(state_dir / "safety_audit_v4.db")
    store1 = EncryptedAlertConfigStore(state_dir=state_dir, audit_store=audit)
    store1.save_encrypted(bot_token=_TEST_BOT_TOKEN, chat_id="-1001122334455")

    # Simulate master key rotation / wrong key + env fallback configured
    monkeypatch.setenv("AQTS_ALERT_CONFIG_MASTER_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", _TEST_OLD_BOT_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100555666777")

    app = create_app(state_dir=state_dir)
    client = TestClient(app)
    health = client.get("/api/v4/safety/status").json()["alert_health"]

    assert health["state"] == "decrypt_failed"
    assert health["label_zh"] == "告警配置无法解密"
    assert health["decrypt_failed"] is True
    assert health["active_source"] == "env_fallback"
    assert any("-100555666777" in m and "告警配置无法解密" in m for m in sent_fallback)

    aud = client.get("/api/v4/safety/audit?severity=ALERT").json()
    assert any(e["event_type"] == "ALERT_CONFIG_DECRYPT_FAILED" for e in aud["events"])


def test_task11_forged_proxy_secret_neither_leaks_header_nor_triggers_lockout_dos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _setup_env(monkeypatch)
    state_dir = tmp_path / "state_proxy_forged"
    app = create_app(state_dir=state_dir)
    client = TestClient(app)

    forged_secret = "forged-attacker-proxy-secret-val-889900"
    responses_text: list[str] = []
    for i in range(10):
        resp = client.put(
            "/api/v4/safety/alerts/config",
            json={
                "bot_token": _TEST_BOT_TOKEN,
                "chat_id": "-1001122334455",
                "operator_password": f"attacker-guess-{i}",
            },
            headers={
                "X-AQTS-CSRF": "1",
                "Origin": "https://aqts.quoriva.eu.cc",
                "X-AQTS-Proxy-Secret": forged_secret,
            },
        )
        assert resp.status_code == 403
        responses_text.append(resp.text)

    # Forged X-AQTS-Proxy-Secret is rejected at Scheme A BEFORE operator auth counter,
    # so attacker requests CANNOT trigger global operator password lockout DoS.
    r_ok = client.put(
        "/api/v4/safety/alerts/config",
        json={
            "bot_token": _TEST_BOT_TOKEN,
            "chat_id": "-1001122334455",
            "operator_password": _TEST_OPERATOR_PWD,
        },
        headers=_valid_headers(),
    )
    assert r_ok.status_code == 200

    aud_resp = client.get("/api/v4/safety/audit?limit=200")
    with sqlite3.connect(str(state_dir / "safety_audit_v4.db")) as conn:
        raw_db_text = "\n".join(str(r) for r in conn.execute("SELECT * FROM immutable_audit_log").fetchall())

    combined = "\n".join([caplog.text, *responses_text, aud_resp.text, raw_db_text])
    assert forged_secret not in combined
    assert _TEST_PROXY_SECRET not in combined


def test_task11_manual_emergency_unlock_cli_restores_access_and_writes_hash_chained_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup_env(monkeypatch)
    state_dir = tmp_path / "state_manual_unlock"
    app = create_app(state_dir=state_dir)
    client = TestClient(app)

    for i in range(5):
        r = client.put(
            "/api/v4/safety/alerts/config",
            json={
                "bot_token": _TEST_BOT_TOKEN,
                "chat_id": "-1001122334455",
                "operator_password": f"bad-pwd-{i}",
            },
            headers=_valid_headers(),
        )
        assert r.status_code == 403

    r_locked = client.put(
        "/api/v4/safety/alerts/config",
        json={
            "bot_token": _TEST_BOT_TOKEN,
            "chat_id": "-1001122334455",
            "operator_password": _TEST_OPERATOR_PWD,
        },
        headers=_valid_headers(),
    )
    assert r_locked.status_code == 403
    assert "已锁定" in r_locked.json()["detail"]

    gk = SafetyGatekeeper(state_dir / "safety_audit_v4.db", env_trading_mode="paper")
    with pytest.raises(ProtectedModuleViolationError):
        gk.clear_operator_auth_lockout(reason="test", actor="ai_agent")
    with pytest.raises(ValueError):
        gk.clear_operator_auth_lockout(reason="   ", actor="operator")

    rc = _cli_main(
        [
            "--clear-operator-lockout",
            "--state-dir",
            str(state_dir),
            "--reason",
            "operator_console_emergency_unlock",
            "--actor",
            "ssh_operator",
        ]
    )
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["ok"] is True
    assert cli_out["chain_valid"] is True
    assert cli_out["event_type"] == "OPERATOR_AUTH_LOCKOUT_RESET_MANUAL"

    aud = client.get("/api/v4/safety/audit?event_type=OPERATOR_AUTH_LOCKOUT_RESET_MANUAL").json()
    assert aud["chain_valid"] is True
    assert len(aud["events"]) == 1
    ev = aud["events"][0]
    assert ev["severity"] == "ALERT"
    assert ev["actor"] == "ssh_operator"
    assert ev["payload"]["previous_failures"] == 5
    assert ev["payload"]["reason"] == "operator_console_emergency_unlock"

    r_unlocked = client.put(
        "/api/v4/safety/alerts/config",
        json={
            "bot_token": _TEST_BOT_TOKEN,
            "chat_id": "-1001122334455",
            "operator_password": _TEST_OPERATOR_PWD,
        },
        headers=_valid_headers(),
    )
    assert r_unlocked.status_code == 200


def test_task11_startup_fails_loudly_when_any_of_four_security_env_vars_missing_or_malformed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets

    ephemeral_vars = {
        "AQTS_GATEKEEPER_SIGNING_KEY": secrets.token_urlsafe(32),
        "AQTS_ALERT_CONFIG_MASTER_KEY": Fernet.generate_key().decode("ascii"),
        "AQTS_PROXY_SHARED_SECRET": secrets.token_urlsafe(24),
        "AQTS_OPERATOR_PASSWORD_HASH": hash_operator_password(secrets.token_urlsafe(16)),
    }
    for k, v in ephemeral_vars.items():
        monkeypatch.setenv(k, v)

    # Both OFFLINE_REPLAY and SHADOW_ONLINE succeed when all 4 vars are valid
    for mode in (RuntimeMode.OFFLINE_REPLAY, RuntimeMode.SHADOW_ONLINE):
        st_dir = tmp_path / f"ok_{mode.value}"
        app = create_app(state_dir=st_dir, runtime_mode=mode)
        assert TestClient(app).get("/api/health").json()["status"] == "OK"
        assert (st_dir / "modes" / "broker_paper" / "paper_oms.db").exists()

    # Missing ANY single variable -> explicit RuntimeError (fail-closed)
    for missing_key in tuple(ephemeral_vars.keys()):
        for k, v in ephemeral_vars.items():
            monkeypatch.setenv(k, v)
        monkeypatch.delenv(missing_key, raising=False)
        with pytest.raises(RuntimeError, match=f"STARTUP_SECURITY_ENV_ERROR: {missing_key}"):
            create_app(state_dir=tmp_path / f"missing_{missing_key}")

    # Weak/malformed variants -> explicit RuntimeError
    for k, v in ephemeral_vars.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("AQTS_GATEKEEPER_SIGNING_KEY", "too-short")
    with pytest.raises(RuntimeError, match="AQTS_GATEKEEPER_SIGNING_KEY"):
        create_app(state_dir=tmp_path / "short_signing")

    monkeypatch.setenv("AQTS_GATEKEEPER_SIGNING_KEY", ephemeral_vars["AQTS_GATEKEEPER_SIGNING_KEY"])
    monkeypatch.setenv("AQTS_ALERT_CONFIG_MASTER_KEY", "short-master")
    with pytest.raises(RuntimeError, match="AQTS_ALERT_CONFIG_MASTER_KEY"):
        create_app(state_dir=tmp_path / "short_master")

    monkeypatch.setenv("AQTS_ALERT_CONFIG_MASTER_KEY", ephemeral_vars["AQTS_ALERT_CONFIG_MASTER_KEY"])
    monkeypatch.setenv("AQTS_PROXY_SHARED_SECRET", "short")
    with pytest.raises(RuntimeError, match="AQTS_PROXY_SHARED_SECRET"):
        create_app(state_dir=tmp_path / "short_proxy")

    monkeypatch.setenv("AQTS_PROXY_SHARED_SECRET", ephemeral_vars["AQTS_PROXY_SHARED_SECRET"])
    monkeypatch.setenv("AQTS_OPERATOR_PASSWORD_HASH", "not-a-valid-scrypt-hash")
    with pytest.raises(RuntimeError, match="AQTS_OPERATOR_PASSWORD_HASH"):
        create_app(state_dir=tmp_path / "bad_hash")
