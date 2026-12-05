"""Stage G1 unit tests for LocalSimulationAccount, IndependentRiskEngine, and platform_ops."""

from __future__ import annotations

import errno
import json
import sqlite3
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_core.platform_ops import (
    backup_application_state,
    backup_directory_verified,
    diagnose_system_health,
    restore_application_state,
    restore_directory_verified,
)
from aqts_core.types import Currency, Market, RiskAction, Side
from aqts_portfolio.multi_currency_ledger import FxRateQuote, PitFxRateTable
from aqts_risk.risk_engine import HardRiskLimits, IndependentRiskEngine, OrderRiskContext
from aqts_trading.local_oms import LocalOrderState, LocalSimulationAccount


def _fx_table_hkd_usd(rate: str = "0.128205") -> PitFxRateTable:
    return PitFxRateTable(
        (
            FxRateQuote(
                from_currency=Currency.HKD,
                to_currency=Currency.USD,
                rate=Decimal(rate),
                available_at_utc=datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
                source="TEST_FX",
            ),
            FxRateQuote(
                from_currency=Currency.USD,
                to_currency=Currency.HKD,
                rate=Decimal("7.800000"),
                available_at_utc=datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
                source="TEST_FX",
            ),
        )
    )


def test_concurrent_double_submit_idempotency_and_get_order(tmp_path: Path) -> None:
    db_file = tmp_path / "oms_concurrent.sqlite"
    acc = LocalSimulationAccount(initial_usd=Decimal("100000.00"), db_path=db_file)
    try:
        now = datetime.now(UTC)
        n_threads = 8
        barrier = threading.Barrier(n_threads)

        def _worker() -> tuple[str, int, LocalOrderState]:
            barrier.wait(timeout=5.0)
            ord_obj = acc.submit_local_order_idempotent(
                client_order_id="CID-CONC-001",
                symbol="SYN_AAPL.US",
                market=Market.US,
                currency=Currency.USD,
                side=Side.BUY,
                quantity=50,
                price=Decimal("200.00"),
                reference_price=Decimal("200.00"),
                quote_ts_utc=now,
            )
            return ord_obj.client_order_id, ord_obj.filled_qty, ord_obj.state

        with ThreadPoolExecutor(max_workers=n_threads) as pool:
            results = list(pool.map(lambda _: _worker(), range(n_threads)))

        assert all(r == ("CID-CONC-001", 50, LocalOrderState.FILLED) for r in results)
        assert acc.ledger.positions["SYN_AAPL.US"].quantity == 50
        # 100000 - (50 * 200 + 1 fee) = 89999.00
        assert acc.ledger.cash[Currency.USD] == Decimal("89999.00")

        # get_order works both from memory and directly from SQLite when cache is cleared
        assert acc.get_order("CID-CONC-001") is not None
        assert acc.get_order("DOES-NOT-EXIST") is None
        acc.orders.clear()
        fetched = acc.get_order("CID-CONC-001")
        assert fetched is not None
        assert fetched.filled_qty == 50
        assert fetched.limit_or_ref_price == Decimal("200.00")
    finally:
        acc.close()


def test_cross_connection_atomic_duplicate_block(tmp_path: Path) -> None:
    db_file = tmp_path / "oms_cross.sqlite"
    acc1 = LocalSimulationAccount(initial_usd=Decimal("100000.00"), db_path=db_file)
    acc2 = LocalSimulationAccount(initial_usd=Decimal("100000.00"), db_path=db_file)
    try:
        now = datetime.now(UTC)
        barrier = threading.Barrier(2)

        def _submit(account: LocalSimulationAccount, replay: bool) -> str:
            barrier.wait(timeout=5.0)
            try:
                res = account.submit_local_order(
                    client_order_id="CID-CROSS-001",
                    symbol="SYN_AAPL.US",
                    market=Market.US,
                    currency=Currency.USD,
                    side=Side.BUY,
                    quantity=25,
                    price=Decimal("100.00"),
                    reference_price=Decimal("100.00"),
                    quote_ts_utc=now,
                    allow_idempotent_replay=replay,
                )
                return f"OK:{res.filled_qty}"
            except ValueError as exc:
                return f"ERR:{exc}"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_submit, acc1, False)
            f2 = pool.submit(_submit, acc2, False)
            outcomes = sorted([f1.result(), f2.result()])

        assert outcomes[0].startswith("ERR:Duplicate client_order_id")
        assert outcomes[1] == "OK:25"
    finally:
        acc1.close()
        acc2.close()


def test_idempotency_key_conflict_and_quantity_lot_validation(tmp_path: Path) -> None:
    acc = LocalSimulationAccount(
        initial_usd=Decimal("100000.00"),
        initial_hkd=Decimal("500000.00"),
        db_path=tmp_path / "oms_val.sqlite",
    )
    try:
        now = datetime.now(UTC)
        first = acc.submit_local_order(
            client_order_id="CID-KEY-1",
            symbol="SYN_AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.BUY,
            quantity=10,
            price=Decimal("200.00"),
            reference_price=Decimal("200.00"),
            quote_ts_utc=now,
            allow_idempotent_replay=True,
        )
        assert first.state == LocalOrderState.FILLED

        # Equivalent Decimal precision ("200" == "200.00") replays cleanly
        replay = acc.submit_local_order(
            client_order_id="CID-KEY-1",
            symbol="SYN_AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.BUY,
            quantity=10,
            price=Decimal("200"),
            reference_price=Decimal("200"),
            quote_ts_utc=now,
            allow_idempotent_replay=True,
        )
        assert replay.client_order_id == "CID-KEY-1"
        assert acc.ledger.positions["SYN_AAPL.US"].quantity == 10

        # Conflicting quantity / price / side / symbol must raise ValueError
        with pytest.raises(ValueError, match="Idempotency key conflict"):
            acc.submit_local_order(
                client_order_id="CID-KEY-1",
                symbol="SYN_AAPL.US",
                market=Market.US,
                currency=Currency.USD,
                side=Side.BUY,
                quantity=20,
                price=Decimal("200.00"),
                reference_price=Decimal("200.00"),
                quote_ts_utc=now,
                allow_idempotent_replay=True,
            )

        # Reject bool, float, zero, negative quantity
        for bad_qty in (True, False, 1.7, 0, -10):
            with pytest.raises(ValueError, match="positive integer"):
                acc.submit_local_order(
                    client_order_id=f"CID-BAD-{bad_qty}",
                    symbol="SYN_AAPL.US",
                    market=Market.US,
                    currency=Currency.USD,
                    side=Side.BUY,
                    quantity=bad_qty,  # type: ignore[arg-type]
                    price=Decimal("200.00"),
                    reference_price=Decimal("200.00"),
                    quote_ts_utc=now,
                )
            d_bad = acc.evaluate_local_risk(
                "SYN_AAPL.US",
                Market.US,
                Currency.USD,
                Side.BUY,
                bad_qty,  # type: ignore[arg-type]
                Decimal("200.00"),
                Decimal("200.00"),
                now,
                now,
                "manual_sim",
            )
            assert d_bad.action == RiskAction.REJECT
            assert d_bad.reason == "INVALID_ORDER"

        # HK market requires lot size multiple of 100 by default
        with pytest.raises(ValueError, match="multiple of 100"):
            acc.submit_local_order(
                client_order_id="CID-HK-ODD",
                symbol="0700.HK",
                market=Market.HK,
                currency=Currency.HKD,
                side=Side.BUY,
                quantity=50,
                price=Decimal("300.00"),
                reference_price=Decimal("300.00"),
                quote_ts_utc=now,
                fx_table=_fx_table_hkd_usd(),
            )

        d_hk_odd = acc.evaluate_local_risk(
            "0700.HK",
            Market.HK,
            Currency.HKD,
            Side.BUY,
            50,
            Decimal("300.00"),
            Decimal("300.00"),
            now,
            now,
            "manual_sim",
            fx_table=_fx_table_hkd_usd(),
        )
        assert d_hk_odd.action == RiskAction.REJECT
        assert d_hk_odd.reason == "INVALID_LOT_SIZE"

        # Valid 100-lot HK order succeeds when FX table is provided
        hk_ok = acc.submit_local_order(
            client_order_id="CID-HK-100",
            symbol="0700.HK",
            market=Market.HK,
            currency=Currency.HKD,
            side=Side.BUY,
            quantity=100,
            price=Decimal("300.00"),
            reference_price=Decimal("300.00"),
            quote_ts_utc=now,
            fx_table=_fx_table_hkd_usd(),
        )
        assert hk_ok.state == LocalOrderState.FILLED
        assert hk_ok.filled_qty == 100
    finally:
        acc.close()


def test_v1_to_v2_sqlite_migration_and_restart_recovery(tmp_path: Path) -> None:
    v1_db = tmp_path / "legacy_v1.sqlite"
    now = datetime.now(UTC)
    conn = sqlite3.connect(str(v1_db))
    try:
        conn.executescript(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at_utc TEXT NOT NULL
            );
            CREATE TABLE account_state (
                account_id TEXT PRIMARY KEY,
                usd_cash TEXT NOT NULL,
                hkd_cash TEXT NOT NULL,
                frozen INTEGER NOT NULL,
                kill_switch_active INTEGER NOT NULL,
                kill_switch_reason TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            );
            CREATE TABLE positions (
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                currency TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                avg_cost TEXT NOT NULL,
                realized_pnl TEXT NOT NULL,
                PRIMARY KEY (account_id, symbol)
            );
            CREATE TABLE position_cost_basis (
                account_id TEXT NOT NULL, symbol TEXT NOT NULL, amount TEXT NOT NULL,
                PRIMARY KEY (account_id, symbol)
            );
            CREATE TABLE order_intents (
                client_order_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                currency TEXT NOT NULL,
                side TEXT NOT NULL,
                requested_qty INTEGER NOT NULL,
                filled_qty INTEGER NOT NULL,
                price TEXT NOT NULL,
                state TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            CREATE TABLE event_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL,
                event_type TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            """
        )
        conn.execute("INSERT INTO schema_migrations VALUES (1, ?)", (now.isoformat(),))
        conn.execute(
            "INSERT INTO account_state VALUES (?, ?, ?, 0, 0, '', ?)",
            ("LOCAL_SIM_001", "80000.00", "0.00", now.isoformat()),
        )
        conn.execute(
            "INSERT INTO positions VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("LOCAL_SIM_001", "SYN_AAPL.US", "US", "USD", 100, "200.0000", "0.00"),
        )
        conn.execute(
            "INSERT INTO position_cost_basis VALUES (?, ?, ?)",
            ("LOCAL_SIM_001", "SYN_AAPL.US", "20000.00"),
        )
        conn.execute(
            "INSERT INTO order_intents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "LEGACY-001",
                "LOCAL_SIM_001",
                "SYN_AAPL.US",
                "US",
                "USD",
                "BUY",
                100,
                100,
                "200.00",
                "FILLED",
                "manual_sim",
                now.isoformat(),
                "local_sim_matched",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # Open migrated account and verify schema v2 + seeded watermarks
    acc = LocalSimulationAccount(db_path=v1_db)
    try:
        assert acc.peak_nav_base == Decimal("100000.00")
        assert acc.day_start_nav_base == Decimal("100000.00")
        assert acc.day_start_date == now.date()
        assert acc.get_order("LEGACY-001") is not None

        # Mark-to-market drop of 6% triggers daily loss limit on migrated DB
        d_loss = acc.evaluate_local_risk(
            "SYN_AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            10,
            Decimal("140.00"),
            Decimal("140.00"),
            now,
            now,
            "manual_sim",
            mark_prices={"SYN_AAPL.US": Decimal("140.00")},
        )
        assert d_loss.action == RiskAction.REJECT
        assert d_loss.reason == "DAILY_LOSS_LIMIT_BREACHED"
    finally:
        acc.close()

    # Verify schema_migrations recorded v2
    verify_conn = sqlite3.connect(str(v1_db))
    try:
        versions = {
            int(r[0])
            for r in verify_conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        assert versions == {1, 2}
    finally:
        verify_conn.close()


def test_mtm_drawdown_daily_loss_and_missing_fx_fail_closed(tmp_path: Path) -> None:
    db_file = tmp_path / "oms_mtm.sqlite"
    acc = LocalSimulationAccount(initial_usd=Decimal("100000.00"), db_path=db_file)
    try:
        t0 = datetime.now(UTC)
        # Buy 100 @ 200 (nav = 99999 after $1 fee)
        ord1 = acc.submit_local_order(
            "MTM-1",
            "SYN_AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            100,
            Decimal("200.00"),
            Decimal("200.00"),
            t0,
        )
        assert ord1.state == LocalOrderState.FILLED

        # MTM rise to 250 -> peak updates to 79999 + 25000 = 104999.00
        d_peak = acc.evaluate_local_risk(
            "SYN_AAPL.US",
            Market.US,
            Currency.USD,
            Side.SELL,
            10,
            Decimal("250.00"),
            Decimal("250.00"),
            t0,
            t0,
            "manual_sim",
            mark_prices={"SYN_AAPL.US": Decimal("250.00")},
        )
        assert d_peak.action == RiskAction.APPROVE
        assert acc.peak_nav_base == Decimal("104999.00")

        # Next day: day_start_nav_base resets to current NAV (104999.00 at price 250),
        # then a drop to 85 -> MTM NAV = 79999 + 8500 = 88499 (drawdown 15.71% >= 15%) -> FREEZE
        t1 = t0 + timedelta(days=1)
        d_roll = acc.evaluate_local_risk(
            "SYN_AAPL.US",
            Market.US,
            Currency.USD,
            Side.SELL,
            10,
            Decimal("250.00"),
            Decimal("250.00"),
            t1,
            t1,
            "manual_sim",
            mark_prices={"SYN_AAPL.US": Decimal("250.00")},
        )
        assert d_roll.action == RiskAction.APPROVE
        assert acc.day_start_nav_base == Decimal("104999.00")

        d_dd = acc.evaluate_local_risk(
            "SYN_AAPL.US",
            Market.US,
            Currency.USD,
            Side.SELL,
            10,
            Decimal("85.00"),
            Decimal("85.00"),
            t1,
            t1,
            "manual_sim",
            mark_prices={"SYN_AAPL.US": Decimal("85.00")},
        )
        assert d_dd.action == RiskAction.FREEZE
        assert d_dd.reason == "MAX_DRAWDOWN_BREACHED"
        assert acc.risk_engine.kill_switch_active is True
    finally:
        acc.close()

    # Restart and verify peak_nav_base and kill_switch persisted
    acc_restarted = LocalSimulationAccount(db_path=db_file)
    try:
        assert acc_restarted.peak_nav_base == Decimal("104999.00")
        assert acc_restarted.risk_engine.kill_switch_active is True
    finally:
        acc_restarted.close()

    # Missing FX fail-closed tests
    mc = LocalSimulationAccount(
        initial_usd=Decimal("100000.00"),
        initial_hkd=Decimal("500000.00"),
        db_path=tmp_path / "oms_fx.sqlite",
    )
    try:
        now = datetime.now(UTC)
        # HKD order without FX table -> REJECT MISSING_FX_RATE
        d_no_fx = mc.evaluate_local_risk(
            "0700.HK",
            Market.HK,
            Currency.HKD,
            Side.BUY,
            100,
            Decimal("300.00"),
            Decimal("300.00"),
            now,
            now,
            "manual_sim",
            fx_table=None,
        )
        assert d_no_fx.action == RiskAction.REJECT
        assert d_no_fx.reason == "MISSING_FX_RATE"

        # Empty FX table -> REJECT MISSING_FX_RATE
        d_empty_fx = mc.evaluate_local_risk(
            "0700.HK",
            Market.HK,
            Currency.HKD,
            Side.BUY,
            100,
            Decimal("300.00"),
            Decimal("300.00"),
            now,
            now,
            "manual_sim",
            fx_table=PitFxRateTable(),
        )
        assert d_empty_fx.action == RiskAction.REJECT
        assert d_empty_fx.reason == "MISSING_FX_RATE"

        # Open an HK position with valid FX table, then evaluate USD order without FX -> REJECT
        hk_fill = mc.submit_local_order(
            "HK-FILL-1",
            "0700.HK",
            Market.HK,
            Currency.HKD,
            Side.BUY,
            100,
            Decimal("300.00"),
            Decimal("300.00"),
            now,
            fx_table=_fx_table_hkd_usd(),
        )
        assert hk_fill.state == LocalOrderState.FILLED

        d_us_without_fx = mc.evaluate_local_risk(
            "SYN_AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            10,
            Decimal("200.00"),
            Decimal("200.00"),
            now,
            now,
            "manual_sim",
            fx_table=None,
        )
        assert d_us_without_fx.action == RiskAction.REJECT
        assert d_us_without_fx.reason == "MISSING_FX_RATE"
    finally:
        mc.close()


def test_risk_engine_fail_closed_nan_inf_future_stale_and_zero_nav() -> None:
    eng = IndependentRiskEngine(HardRiskLimits())
    now = datetime.now(UTC)

    def _ctx(**overrides: object) -> OrderRiskContext:
        base: dict[str, object] = {
            "symbol": "SYN_AAPL.US",
            "market": Market.US,
            "side": Side.BUY,
            "quantity": 10,
            "order_price": Decimal("100.00"),
            "reference_price": Decimal("100.00"),
            "quote_timestamp_utc": now,
            "now_utc": now,
            "account_nav": Decimal("100000.00"),
            "current_symbol_mv": Decimal("0.00"),
            "current_total_mv": Decimal("0.00"),
            "current_drawdown_pct": Decimal("0.00"),
            "current_daily_loss_pct": Decimal("0.00"),
            "strategy_id": "test_strat",
        }
        base.update(overrides)
        return OrderRiskContext(**base)  # type: ignore[arg-type]

    # NaN / Inf / non-positive prices
    for bad_px in (
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("0"),
        Decimal("-5"),
    ):
        assert eng.evaluate_order(_ctx(order_price=bad_px)).reason == "INVALID_PRICE"
        assert eng.evaluate_order(_ctx(reference_price=bad_px)).reason == "INVALID_PRICE"

    # NaN risk metrics
    assert (
        eng.evaluate_order(_ctx(current_drawdown_pct=Decimal("NaN"))).reason
        == "INVALID_RISK_METRICS"
    )
    assert (
        eng.evaluate_order(_ctx(current_daily_loss_pct=Decimal("NaN"))).reason
        == "INVALID_RISK_METRICS"
    )
    assert eng.evaluate_order(_ctx(account_nav=Decimal("NaN"))).reason == "INVALID_RISK_METRICS"

    # Zero NAV on BUY
    assert eng.evaluate_order(_ctx(account_nav=Decimal("0"))).reason == "INSUFFICIENT_NAV"

    # Future-dated and stale quotes
    assert (
        eng.evaluate_order(_ctx(quote_timestamp_utc=now + timedelta(seconds=5))).reason
        == "FUTURE_QUOTE_TIMESTAMP"
    )
    assert (
        eng.evaluate_order(_ctx(quote_timestamp_utc=now - timedelta(seconds=301))).reason
        == "STALE_MARKET_DATA"
    )

    # Naive quote timestamp
    assert (
        eng.evaluate_order(_ctx(quote_timestamp_utc=datetime(2026, 1, 1, 12, 0))).reason
        == "INVALID_QUOTE_TIMESTAMP"
    )


def test_backup_wal_snapshot_and_error_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "parquet_lake").mkdir()
    (state_dir / "parquet_lake" / "marker.txt").write_text("lake-ok", encoding="utf-8")

    # Keep LocalSimulationAccount open in WAL mode while backing up!
    oms_db = state_dir / "local_oms.db"
    acc = LocalSimulationAccount(initial_usd=Decimal("100000.00"), db_path=oms_db)
    try:
        now = datetime.now(UTC)
        acc.submit_local_order(
            "WAL-ORDER-1",
            "SYN_AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            20,
            Decimal("150.00"),
            Decimal("150.00"),
            now,
        )
        # Also create a second SQLite DB with uncommitted WAL frames via open connection
        extra_db = state_dir / "aqts_state.db"
        extra_conn = sqlite3.connect(str(extra_db))
        extra_conn.execute("PRAGMA journal_mode=WAL;")
        extra_conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
        extra_conn.execute("INSERT INTO kv VALUES ('wal_key', 'wal_val')")
        extra_conn.commit()
        try:
            backups_dir = state_dir / "backups"
            arc = backups_dir / "snapshot.zip"
            report = backup_application_state(state_dir, arc)
            assert Path(str(report["archive_path"])).is_file()
            assert int(str(report["file_count"])) >= 3
        finally:
            extra_conn.close()
    finally:
        acc.close()

    # Restore to fresh directory and verify WAL data + OMS state survived intact
    restored_dir = tmp_path / "restored"
    count = restore_application_state(backups_dir / "snapshot.zip", restored_dir)
    assert count >= 3
    assert (restored_dir / "parquet_lake" / "marker.txt").read_text(encoding="utf-8") == "lake-ok"

    restored_acc = LocalSimulationAccount(db_path=restored_dir / "local_oms.db")
    try:
        o = restored_acc.get_order("WAL-ORDER-1")
        assert o is not None and o.filled_qty == 20
        assert restored_acc.ledger.positions["SYN_AAPL.US"].quantity == 20
    finally:
        restored_acc.close()

    restored_extra = sqlite3.connect(str(restored_dir / "aqts_state.db"))
    try:
        assert restored_extra.execute("SELECT v FROM kv WHERE k='wal_key'").fetchone() == (
            "wal_val",
        )
    finally:
        restored_extra.close()

    # PermissionError during archive write leaves zero partial files
    err_dir = tmp_path / "err_backups"
    err_dir.mkdir()

    def _raise_perm(*args: object, **kwargs: object) -> None:
        raise PermissionError("simulated permission denied")

    monkeypatch.setattr(zipfile.ZipFile, "writestr", _raise_perm)
    with pytest.raises(PermissionError, match="Permission denied"):
        backup_application_state(state_dir, err_dir / "perm_fail.zip")
    assert list(err_dir.iterdir()) == []

    # OSError (ENOSPC disk full) during archive write preserves errno and cleans temp files
    def _raise_enospc(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(zipfile.ZipFile, "writestr", _raise_enospc)
    with pytest.raises(OSError) as exc_info:
        backup_application_state(state_dir, err_dir / "disk_full.zip")
    assert exc_info.value.errno == errno.ENOSPC
    assert list(err_dir.iterdir()) == []
    monkeypatch.undo()

    # Real SQLite exclusive lock failure (non-WAL DB under BEGIN EXCLUSIVE)
    # raises OSError and cleans up any incomplete archive artifacts.
    lock_db = state_dir / "locked_test.db"
    lock_conn = sqlite3.connect(str(lock_db))
    try:
        lock_conn.execute("PRAGMA journal_mode=DELETE;")
        lock_conn.execute("CREATE TABLE t (x INT)")
        lock_conn.commit()
        lock_conn.execute("BEGIN EXCLUSIVE")
        with pytest.raises(OSError, match="SQLite lock/backup failure"):
            backup_application_state(state_dir, err_dir / "locked.zip")
        assert list(err_dir.iterdir()) == []
    finally:
        lock_conn.rollback()
        lock_conn.close()
        lock_db.unlink(missing_ok=True)

    # Path traversal in BACKUP_MANIFEST.json must be rejected without writing any file
    bad_zip = tmp_path / "traversal.zip"
    payload = b"evil"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", payload)
        zf.writestr(
            "BACKUP_MANIFEST.json",
            json.dumps({"../escape.txt": "0" * 64}),
        )
    clean_dst = tmp_path / "clean_restore"
    with pytest.raises(ValueError, match="Path traversal blocked"):
        restore_directory_verified(bad_zip, clean_dst)
    assert list(clean_dst.iterdir()) == []

    # diagnose_system_health and backup_directory_verified sanity check
    health = diagnose_system_health(tmp_path / "health_dir")
    assert health["status"] in ("HEALTHY", "LOW_DISK_WARNING")
    ok_arc = tmp_path / "dir_ok.zip"
    meta = backup_directory_verified(state_dir / "parquet_lake", ok_arc)
    assert meta["file_count"] == 1
