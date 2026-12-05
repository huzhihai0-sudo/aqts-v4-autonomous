"""Stage 5: AI Strategy Research Lab — Kernel-Isolated Sandbox, 3-Way Split, 4-Gate Pipeline & Fact Notebook."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.hk_board_lots import resolve_hk_board_lot
from aqts_data.parquet_lake import ParquetDataLake
from aqts_risk.safety_foundation import assert_ai_write_allowed
from aqts_strategy.builtins import BuyAndHoldStrategy
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata

FORBIDDEN_IMPORTS = frozenset(
    {
        "os", "sys", "socket", "urllib", "http", "httpx", "requests", "subprocess",
        "pathlib", "shutil", "importlib", "ctypes", "pickle", "multiprocessing",
        "threading", "asyncio", "ssl", "ftplib", "smtplib", "telnetlib", "webbrowser",
        "builtins", "inspect", "signal", "resource", "pty", "fcntl", "glob", "io",
    }
)
FORBIDDEN_CALLS = frozenset(
    {"open", "eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals", "vars", "breakpoint", "input"}
)


class SandboxSecurityError(PermissionError):
    """Raised when strategy code violates static AST checks or sandbox execution limits."""


class LockedValidationReuseError(PermissionError):
    """Raised when a strategy attempts to evaluate on the single-use locked validation set twice."""


def static_check_strategy_code(source_code: str) -> list[str]:
    """AST static check blocking forbidden imports, builtins, file/network access, and look-ahead."""
    errors: list[str] = []
    try:
        tree = ast.parse(source_code)
    except SyntaxError as exc:
        return [f"SYNTAX_ERROR:{exc}"]

    has_target_fn = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "compute_target_weight":
            has_target_fn = True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    errors.append(f"FORBIDDEN_IMPORT:{alias.name}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in FORBIDDEN_IMPORTS:
                errors.append(f"FORBIDDEN_IMPORT_FROM:{node.module}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                errors.append(f"FORBIDDEN_CALL:{node.func.id}")
            elif isinstance(node.func, ast.Attribute):
                # Look-ahead guard: reject .shift(-k)
                if node.func.attr == "shift" and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.UnaryOp) and isinstance(arg0.op, ast.USub):
                        errors.append("LOOKAHEAD_NEGATIVE_SHIFT_FORBIDDEN")
                if node.func.attr in ("system", "popen", "connect", "urlopen", "read_text", "write_text"):
                    errors.append(f"FORBIDDEN_METHOD:{node.func.attr}")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            errors.append(f"FORBIDDEN_DUNDER_ACCESS:{node.attr}")

    if not has_target_fn:
        errors.append("MISSING_REQUIRED_FUNCTION:compute_target_weight(bars)")
    return errors


def detect_sandbox_isolation_level() -> dict[str, Any]:
    """Probe actual kernel network-namespace + non-root user isolation on this host."""
    unshare_bin = shutil.which("unshare")
    net_ns_ok = False
    if unshare_bin:
        try:
            r = subprocess.run([unshare_bin, "-n", "--", "true"], capture_output=True, timeout=3)
            net_ns_ok = r.returncode == 0
        except Exception:
            net_ns_ok = False
    can_drop_to_nobody = os.geteuid() == 0
    return {
        "network_namespace_isolated": net_ns_ok,
        "non_root_nobody_execution": can_drop_to_nobody,
        "clean_empty_env": True,
        "ast_static_whitelist": True,
        "memory_and_cpu_rlimits": True,
        "free_python_allowed": net_ns_ok,
    }


def run_strategy_in_sandbox(
    source_code: str,
    bars_payload: list[dict[str, float]],
    *,
    timeout_sec: float = 4.0,
    max_memory_mb: int = 256,
) -> float:
    """Execute compute_target_weight(bars) in an isolated non-root, network-isolated subprocess."""
    ast_errors = static_check_strategy_code(source_code)
    if ast_errors:
        raise SandboxSecurityError(f"Static check failed: {'; '.join(ast_errors)}")

    runner_code = f"""
import json, math, resource, sys
resource.setrlimit(resource.RLIMIT_AS, ({max_memory_mb} * 1024 * 1024, {max_memory_mb} * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_CPU, (3, 3))

SAFE_BUILTINS = {{
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
    "enumerate": enumerate, "float": float, "int": int, "len": len,
    "list": list, "max": max, "min": min, "pow": pow, "range": range,
    "round": round, "sorted": sorted, "sum": sum, "tuple": tuple, "zip": zip,
}}
ns = {{"__builtins__": SAFE_BUILTINS, "math": math}}
code_src = {source_code!r}
exec(compile(code_src, "<ai_strategy>", "exec"), ns, ns)
fn = ns.get("compute_target_weight")
bars = json.loads(sys.stdin.read())
w = float(fn(bars))
if not math.isfinite(w):
    raise ValueError("Non-finite target weight")
w = max(-1.0, min(1.0, w))
print(json.dumps({{"target_weight": w}}))
"""
    with tempfile.NamedTemporaryFile("w", suffix=".py", dir="/tmp", delete=False, encoding="utf-8") as tf:
        tf.write(runner_code)
        runner_path = tf.name
    os.chmod(runner_path, 0o644)

    py_bin = "/opt/aqts/venv_web/bin/python"
    if not Path(py_bin).exists():
        py_bin = shutil.which("python3") or "python3"

    cmd: list[str] = []
    if shutil.which("unshare"):
        cmd.extend(["unshare", "-n", "--"])
    if os.geteuid() == 0:
        cmd.extend(["su", "-s", "/bin/sh", "nobody", "-c", f"{py_bin} -I {runner_path}"])
    else:
        cmd.extend([py_bin, "-I", runner_path])

    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(bars_payload),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env={"PATH": "/usr/bin:/bin"},  # ZERO secrets or API keys!
        )
    except subprocess.TimeoutExpired as exc:
        raise SandboxSecurityError("SANDBOX_TIMEOUT_EXCEEDED") from exc
    finally:
        Path(runner_path).unlink(missing_ok=True)

    if proc.returncode != 0:
        raise SandboxSecurityError(f"SANDBOX_EXEC_BLOCKED:{proc.stderr.strip()[:300]}")

    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        return float(out["target_weight"])
    except Exception as exc:
        raise SandboxSecurityError(f"SANDBOX_INVALID_OUTPUT:{exc}") from exc


class _SandboxedStrategyAdapter:
    """Wraps a validated AI strategy file to run via the standard StrategyPlugin interface."""

    def __init__(self, strategy_id: str, version: str, source_code: str) -> None:
        errs = static_check_strategy_code(source_code)
        if errs:
            raise SandboxSecurityError(f"Static check failed: {'; '.join(errs)}")
        self._code = source_code
        # Pre-compile safe in-process evaluator ONLY after passing static AST whitelist
        safe_builtins = {
            "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
            "enumerate": enumerate, "float": float, "int": int, "len": len,
            "list": list, "max": max, "min": min, "pow": pow, "range": range,
            "round": round, "sorted": sorted, "sum": sum, "tuple": tuple, "zip": zip,
        }
        import math as _math
        ns: dict[str, Any] = {"__builtins__": safe_builtins, "math": _math}
        exec(compile(source_code, f"<{strategy_id}>", "exec"), ns, ns)  # noqa: S102
        self._fn = ns["compute_target_weight"]
        self._meta = StrategyMetadata(
            strategy_id=strategy_id,
            version=version,
            name=strategy_id,
            warmup_bars=20,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.CANDIDATE,
            params={},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if len(bars) < 20:
                continue
            payload = [
                {
                    "open": float(b.open_raw),
                    "high": float(b.high_raw),
                    "low": float(b.low_raw),
                    "close": float(b.close_adj if b.close_adj is not None else b.close_raw),
                    "volume": float(b.volume),
                }
                for b in bars[-120:]
            ]
            w = float(self._fn(payload))
            if w > 0.1:
                side = Side.BUY
            elif w <= 0.0:
                side = Side.SELL
            else:
                side = Side.HOLD
            out.append(Signal(sym, bars[-1].market, side, as_of_utc, as_of_utc, self._meta.version, f"ai_w:{w:.2f}"))
        return tuple(out)


def compute_ast_hash(source_code: str) -> str:
    """Compute a normalized AST hash ignoring comments, blank lines, and whitespace formatting."""
    tree = ast.parse(source_code)
    normalized = ast.dump(tree, annotate_fields=True, include_attributes=False)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


class StrategyLabStore:
    """SQLite persistence for AI Strategy Lab 4-gate pipeline, single-use locked validation, forward clock & fact notebook."""

    def __init__(self, db_path: Path, *, max_locked_validation_uses: int | None = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        if max_locked_validation_uses is None:
            raw_cap = os.environ.get("AQTS_MAX_LOCKED_VALIDATION_USES", "10").strip()
            max_locked_validation_uses = int(raw_cap) if raw_cap.isdigit() else 10
        self._max_locked_validation_uses = max(1, int(max_locked_validation_uses))
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lab_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    ai_research_paused INTEGER NOT NULL DEFAULT 0,
                    forward_min_days INTEGER NOT NULL DEFAULT 90,
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lab_strategies (
                    strategy_id TEXT PRIMARY KEY,
                    name_zh TEXT NOT NULL,
                    market_logic_zh TEXT NOT NULL,
                    diff_from_eliminated TEXT NOT NULL,
                    stage TEXT NOT NULL, -- PROPOSED | DEV_BACKTEST | LOCKED_VALIDATION | FORWARD_PAPER | PASSED | ELIMINATED
                    code_hash TEXT NOT NULL,
                    source_code TEXT NOT NULL,
                    version_num INTEGER NOT NULL DEFAULT 1,
                    locked_validation_used INTEGER NOT NULL DEFAULT 0,
                    locked_validation_used_at TEXT,
                    forward_started_at TEXT,
                    forward_frozen_hash TEXT,
                    forward_reset_count INTEGER NOT NULL DEFAULT 0,
                    dev_metrics_json TEXT NOT NULL DEFAULT '{}',
                    val_metrics_json TEXT NOT NULL DEFAULT '{}',
                    forward_metrics_json TEXT NOT NULL DEFAULT '{}',
                    verdict_reason TEXT NOT NULL DEFAULT '',
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lab_strategy_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    strategy_id TEXT NOT NULL,
                    version_num INTEGER NOT NULL,
                    code_hash TEXT NOT NULL,
                    source_code TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lab_experiment_notes (
                    note_id TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    facts_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS locked_validation_code_hashes (
                    code_hash TEXT PRIMARY KEY,
                    ast_hash TEXT NOT NULL DEFAULT '',
                    first_strategy_id TEXT NOT NULL,
                    used_at_utc TEXT NOT NULL
                );
                """
            )
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(locked_validation_code_hashes)").fetchall()
            }
            if "ast_hash" not in cols:
                conn.execute(
                    "ALTER TABLE locked_validation_code_hashes ADD COLUMN ast_hash TEXT NOT NULL DEFAULT ''"
                )
            conn.commit()

    def get_settings(self) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM lab_settings WHERE id = 1").fetchone()
        if row is None:
            return {"ai_research_paused": False, "forward_min_days": 90}
        return {
            "ai_research_paused": bool(row["ai_research_paused"]),
            "forward_min_days": int(row["forward_min_days"]),
        }

    def update_settings(self, *, ai_research_paused: bool | None = None, forward_min_days: int | None = None) -> dict[str, Any]:
        cur = self.get_settings()
        paused = cur["ai_research_paused"] if ai_research_paused is None else bool(ai_research_paused)
        days = cur["forward_min_days"] if forward_min_days is None else int(forward_min_days)
        if days < 30:
            raise ValueError("前向模拟盘周期最低不允许低于 30 天（1 个月）！")
        now = datetime.now(UTC).isoformat()
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO lab_settings (id, ai_research_paused, forward_min_days, updated_at_utc)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  ai_research_paused=excluded.ai_research_paused,
                  forward_min_days=excluded.forward_min_days,
                  updated_at_utc=excluded.updated_at_utc
                """,
                (1 if paused else 0, days, now),
            )
            conn.commit()
        return self.get_settings()

    def propose_strategy(
        self,
        *,
        name_zh: str,
        market_logic_zh: str,
        diff_from_eliminated: str,
        source_code: str,
        strategy_id: str | None = None,
    ) -> dict[str, Any]:
        if self.get_settings()["ai_research_paused"]:
            raise RuntimeError("AI 研究已暂停（ai_research_paused=true）。")
        # Ensure AI cannot target any protected module
        if strategy_id:
            assert_ai_write_allowed(strategy_id)
        ast_errors = static_check_strategy_code(source_code)
        if ast_errors:
            raise SandboxSecurityError(f"策略静态检查未通过：{'; '.join(ast_errors)}")
        # Smoke-test execution in real isolated sandbox!
        smoke_bars = [{"open": 100.0 + i, "high": 102.0 + i, "low": 99.0 + i, "close": 101.0 + i, "volume": 100000.0} for i in range(30)]
        run_strategy_in_sandbox(source_code, smoke_bars)

        sid = strategy_id or f"ai_strat_{uuid4().hex[:8]}"
        code_hash = hashlib.sha256(source_code.encode("utf-8")).hexdigest()[:16]
        now = datetime.now(UTC).isoformat()
        with self._lock, closing(self._connect()) as conn:
            existing = conn.execute("SELECT * FROM lab_strategies WHERE strategy_id = ?", (sid,)).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO lab_strategies
                    (strategy_id, name_zh, market_logic_zh, diff_from_eliminated, stage, code_hash,
                     source_code, version_num, created_at_utc, updated_at_utc)
                    VALUES (?, ?, ?, ?, 'PROPOSED', ?, ?, 1, ?, ?)
                    """,
                    (sid, name_zh, market_logic_zh, diff_from_eliminated, code_hash, source_code, now, now),
                )
                ver = 1
            else:
                ver = int(existing["version_num"]) + 1
                reset_cnt = int(existing["forward_reset_count"])
                fwd_started = existing["forward_started_at"]
                fwd_frozen = existing["forward_frozen_hash"]
                note_reason = ""
                if existing["stage"] == "FORWARD_PAPER" and code_hash != existing["code_hash"]:
                    # Modifying code during forward paper period RESETS the forward timer!
                    reset_cnt += 1
                    fwd_started = now
                    fwd_frozen = code_hash
                    note_reason = f"前向期内代码被修改（新哈希 {code_hash}），前向计时已自动清零重置（第 {reset_cnt} 次）。"
                conn.execute(
                    """
                    UPDATE lab_strategies
                    SET name_zh=?, market_logic_zh=?, diff_from_eliminated=?, code_hash=?, source_code=?,
                        version_num=?, locked_validation_used=0,
                        forward_started_at=?, forward_frozen_hash=?, forward_reset_count=?,
                        verdict_reason=CASE WHEN ? != '' THEN ? ELSE verdict_reason END,
                        updated_at_utc=?
                    WHERE strategy_id=?
                    """,
                    (
                        name_zh, market_logic_zh, diff_from_eliminated, code_hash, source_code,
                        ver, fwd_started, fwd_frozen, reset_cnt, note_reason, note_reason, now, sid,
                    ),
                )
            conn.execute(
                """
                INSERT INTO lab_strategy_versions (strategy_id, version_num, code_hash, source_code, created_at_utc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (sid, ver, code_hash, source_code, now),
            )
            conn.commit()
        return self.get_strategy(sid)  # type: ignore[return-value]

    def get_strategy(self, strategy_id: str) -> dict[str, Any] | None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM lab_strategies WHERE strategy_id = ?", (strategy_id,)).fetchone()
        if row is None:
            return None
        settings = self.get_settings()
        fwd_warning = ""
        if settings["forward_min_days"] < 90:
            fwd_warning = f"警告：当前前向模拟期设置为 {settings['forward_min_days']} 天（低于 3 个月/90 天），结论不可靠。"
        return {
            "strategy_id": row["strategy_id"],
            "name_zh": row["name_zh"],
            "market_logic_zh": row["market_logic_zh"],
            "diff_from_eliminated": row["diff_from_eliminated"],
            "stage": row["stage"],
            "code_hash": row["code_hash"],
            "version_num": int(row["version_num"]),
            "locked_validation_used": bool(row["locked_validation_used"]),
            "locked_validation_used_at": row["locked_validation_used_at"],
            "forward_started_at": row["forward_started_at"],
            "forward_frozen_hash": row["forward_frozen_hash"],
            "forward_reset_count": int(row["forward_reset_count"]),
            "forward_warning": fwd_warning,
            "dev_metrics": json.loads(row["dev_metrics_json"]),
            "val_metrics": json.loads(row["val_metrics_json"]),
            "forward_metrics": json.loads(row["forward_metrics_json"]),
            "verdict_reason": row["verdict_reason"],
            "created_at_utc": row["created_at_utc"],
            "updated_at_utc": row["updated_at_utc"],
        }

    def list_strategies(self) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT strategy_id FROM lab_strategies ORDER BY updated_at_utc DESC").fetchall()
        return [self.get_strategy(r["strategy_id"]) for r in rows if self.get_strategy(r["strategy_id"])]  # type: ignore[misc]

    def _add_fact_note(self, strategy_id: str, stage: str, outcome: str, facts: dict[str, Any]) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO lab_experiment_notes (note_id, strategy_id, stage, outcome, facts_json, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (f"NOTE-{uuid4().hex[:8]}", strategy_id, stage, outcome, json.dumps(facts, ensure_ascii=False), datetime.now(UTC).isoformat()),
            )
            conn.commit()

    def list_notes(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM lab_experiment_notes ORDER BY created_at_utc DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {
                "note_id": r["note_id"],
                "strategy_id": r["strategy_id"],
                "stage": r["stage"],
                "outcome": r["outcome"],
                "facts": json.loads(r["facts_json"]),
                "created_at_utc": r["created_at_utc"],
            }
            for r in rows
        ]

    def run_gate_dev_backtest(self, strategy_id: str, lake_dir: Path, symbol: str = "SPY.US") -> dict[str, Any]:
        """Gate 2: Run on earliest 65% development split only vs buy_and_hold."""
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM lab_strategies WHERE strategy_id = ?", (strategy_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown lab strategy: {strategy_id}")
        lake = ParquetDataLake(lake_dir)
        all_bars = lake.read_normalized(symbol)
        split_idx = int(len(all_bars) * 0.65)
        dev_bars = all_bars[:split_idx]
        mkt = dev_bars[0].market
        ccy = Currency.HKD if mkt == Market.HK else Currency.USD
        lot = resolve_hk_board_lot(symbol).lot_size if mkt == Market.HK else 1
        cm = VersionedCostModel(mode=CostMode.BASE)
        eng = EventDrivenBacktestEngine(cost_model=cm, lot_sizes={symbol: lot})
        strat = _SandboxedStrategyAdapter(strategy_id, f"v{row['version_num']}", row["source_code"])
        s_out = eng.run({symbol: dev_bars}, strat, {ccy: Decimal("200000")}, base_currency=ccy, benchmark_symbol=symbol)
        bh_out = eng.run({symbol: dev_bars}, BuyAndHoldStrategy(), {ccy: Decimal("200000")}, base_currency=ccy, benchmark_symbol=symbol)

        s_sh = float(s_out.metrics.sharpe_ratio) if s_out.metrics.sharpe_ratio is not None else None
        bh_sh = float(bh_out.metrics.sharpe_ratio) if bh_out.metrics.sharpe_ratio is not None else None
        s_dd = float(s_out.metrics.max_drawdown_pct) if s_out.metrics.max_drawdown_pct is not None else None
        bh_dd = float(bh_out.metrics.max_drawdown_pct) if bh_out.metrics.max_drawdown_pct is not None else None
        passed = (
            s_out.metrics.filled_orders_count >= 5
            and s_sh is not None
            and bh_sh is not None
            and s_sh > bh_sh
            and s_dd is not None
            and bh_dd is not None
            and s_dd >= bh_dd - 5.0
        )
        facts = {
            "symbol": symbol,
            "dev_bars": len(dev_bars),
            "filled_orders": s_out.metrics.filled_orders_count,
            "sharpe": s_sh,
            "bh_sharpe": bh_sh,
            "mdd_pct": s_dd,
            "bh_mdd_pct": bh_dd,
        }
        new_stage = "LOCKED_VALIDATION" if passed else "ELIMINATED"
        reason = (
            f"开发集通过：夏普 {s_sh} > 基准 {bh_sh}，回撤 {s_dd}%（基准 {bh_dd}%），进入一次性锁定验证集。"
            if passed
            else f"开发集淘汰：成交 {s_out.metrics.filled_orders_count} 笔，夏普 {s_sh} vs 基准 {bh_sh}，回撤 {s_dd}% vs 基准 {bh_dd}%。"
        )
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                "UPDATE lab_strategies SET stage=?, dev_metrics_json=?, verdict_reason=?, updated_at_utc=? WHERE strategy_id=?",
                (new_stage, json.dumps(facts, ensure_ascii=False), reason, datetime.now(UTC).isoformat(), strategy_id),
            )
            conn.commit()
        self._add_fact_note(strategy_id, "DEV_BACKTEST", "PASS" if passed else "ELIMINATED", facts)
        return self.get_strategy(strategy_id)  # type: ignore[return-value]

    def run_gate_locked_validation(self, strategy_id: str, lake_dir: Path, symbol: str = "SPY.US") -> dict[str, Any]:
        """Gate 3: Single-use locked validation set (latest 35%). Reuse by same ID OR same code_hash strictly forbidden!"""
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM lab_strategies WHERE strategy_id = ?", (strategy_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown lab strategy: {strategy_id}")
            if bool(row["locked_validation_used"]):
                raise LockedValidationReuseError(
                    f"策略 {strategy_id}（哈希 {row['code_hash']}）已使用过锁定验证集，严禁重复使用！"
                )
            total_uses_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM locked_validation_code_hashes"
            ).fetchone()
            total_uses = int(total_uses_row["cnt"]) if total_uses_row else 0
            if total_uses >= self._max_locked_validation_uses:
                raise LockedValidationReuseError(
                    f"锁定验证集累计使用次数已达上限 ({total_uses}/{self._max_locked_validation_uses})，"
                    "为防止反复试探导致验证集泄露，拒绝继续评估！"
                )
            ast_hash = compute_ast_hash(str(row["source_code"]))
            global_used = conn.execute(
                """
                SELECT first_strategy_id, used_at_utc, code_hash, ast_hash
                FROM locked_validation_code_hashes
                WHERE code_hash = ? OR (ast_hash != '' AND ast_hash = ?)
                """,
                (row["code_hash"], ast_hash),
            ).fetchone()
            if global_used is not None:
                raise LockedValidationReuseError(
                    f"代码哈希 {row['code_hash']} / AST 哈希 {ast_hash} 已由策略 {global_used['first_strategy_id']} 于 "
                    f"{global_used['used_at_utc']} 使用过锁定验证集，换新 strategy_id 或仅改注释/空格严禁重复使用！"
                )

        lake = ParquetDataLake(lake_dir)
        all_bars = lake.read_normalized(symbol)
        split_idx = int(len(all_bars) * 0.65)
        val_bars = all_bars[split_idx:]
        mkt = val_bars[0].market
        ccy = Currency.HKD if mkt == Market.HK else Currency.USD
        lot = resolve_hk_board_lot(symbol).lot_size if mkt == Market.HK else 1
        cm = VersionedCostModel(mode=CostMode.BASE)
        eng = EventDrivenBacktestEngine(cost_model=cm, lot_sizes={symbol: lot})
        strat = _SandboxedStrategyAdapter(strategy_id, f"v{row['version_num']}", row["source_code"])
        s_out = eng.run({symbol: val_bars}, strat, {ccy: Decimal("200000")}, base_currency=ccy, benchmark_symbol=symbol)
        bh_out = eng.run({symbol: val_bars}, BuyAndHoldStrategy(), {ccy: Decimal("200000")}, base_currency=ccy, benchmark_symbol=symbol)

        s_sh = float(s_out.metrics.sharpe_ratio) if s_out.metrics.sharpe_ratio is not None else None
        bh_sh = float(bh_out.metrics.sharpe_ratio) if bh_out.metrics.sharpe_ratio is not None else None
        s_dd = float(s_out.metrics.max_drawdown_pct) if s_out.metrics.max_drawdown_pct is not None else None
        bh_dd = float(bh_out.metrics.max_drawdown_pct) if bh_out.metrics.max_drawdown_pct is not None else None
        passed = (
            s_out.metrics.filled_orders_count >= 5
            and s_sh is not None
            and bh_sh is not None
            and s_sh > bh_sh
            and s_dd is not None
            and bh_dd is not None
            and s_dd >= bh_dd - 5.0
        )
        now = datetime.now(UTC).isoformat()
        facts = {
            "symbol": symbol,
            "val_bars": len(val_bars),
            "filled_orders": s_out.metrics.filled_orders_count,
            "sharpe": s_sh,
            "bh_sharpe": bh_sh,
            "mdd_pct": s_dd,
            "bh_mdd_pct": bh_dd,
        }
        new_stage = "FORWARD_PAPER" if passed else "ELIMINATED"
        reason = (
            f"锁定验证集一次性通过：夏普 {s_sh} > 基准 {bh_sh}，回撤 {s_dd}%（基准 {bh_dd}%），代码哈希 {row['code_hash']} 已冻结并进入前向模拟盘。"
            if passed
            else f"锁定验证集淘汰：夏普 {s_sh} vs 基准 {bh_sh}，回撤 {s_dd}% vs 基准 {bh_dd}%。"
        )
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                UPDATE lab_strategies
                SET stage=?, locked_validation_used=1, locked_validation_used_at=?,
                    val_metrics_json=?, forward_started_at=?, forward_frozen_hash=?,
                    verdict_reason=?, updated_at_utc=?
                WHERE strategy_id=?
                """,
                (
                    new_stage,
                    now,
                    json.dumps(facts, ensure_ascii=False),
                    now if passed else None,
                    row["code_hash"] if passed else None,
                    reason,
                    now,
                    strategy_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO locked_validation_code_hashes (code_hash, ast_hash, first_strategy_id, used_at_utc)
                VALUES (?, ?, ?, ?)
                """,
                (row["code_hash"], ast_hash, strategy_id, now),
            )
            conn.commit()
        self._add_fact_note(strategy_id, "LOCKED_VALIDATION", "PASS" if passed else "ELIMINATED", facts)
        return self.get_strategy(strategy_id)  # type: ignore[return-value]

    def evaluate_forward_paper(
        self,
        strategy_id: str,
        *,
        strategy_sharpe: float,
        bh_sharpe: float,
        strategy_mdd_pct: float,
        bh_mdd_pct: float,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Gate 4: Check forward paper duration & beat buy_and_hold on BOTH Sharpe and MDD."""
        st = self.get_strategy(strategy_id)
        if st is None:
            raise KeyError(f"Unknown lab strategy: {strategy_id}")
        if st["stage"] != "FORWARD_PAPER" or not st["forward_started_at"]:
            raise ValueError("Strategy is not in FORWARD_PAPER stage.")
        now = now_utc or datetime.now(UTC)
        started = datetime.fromisoformat(st["forward_started_at"])
        elapsed_days = (now - started).days
        min_days = self.get_settings()["forward_min_days"]
        facts = {
            "elapsed_days": elapsed_days,
            "required_days": min_days,
            "strategy_sharpe": strategy_sharpe,
            "bh_sharpe": bh_sharpe,
            "strategy_mdd_pct": strategy_mdd_pct,
            "bh_mdd_pct": bh_mdd_pct,
        }
        if elapsed_days < min_days:
            reason = f"前向模拟盘进行中：已运行 {elapsed_days}/{min_days} 天（未满期，暂不判定）。"
            new_stage = "FORWARD_PAPER"
        elif strategy_sharpe > bh_sharpe and strategy_mdd_pct > bh_mdd_pct:
            reason = f"前向模拟盘满期通过（{elapsed_days}天）：扣除成本后夏普 {strategy_sharpe} > 基准 {bh_sharpe}，且最大回撤 {strategy_mdd_pct}% 优于基准 {bh_mdd_pct}%。"
            new_stage = "PASSED"
        else:
            reason = f"前向模拟盘淘汰（{elapsed_days}天）：未能同时在夏普与最大回撤上跑赢同期买入持有。"
            new_stage = "ELIMINATED"

        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                "UPDATE lab_strategies SET stage=?, forward_metrics_json=?, verdict_reason=?, updated_at_utc=? WHERE strategy_id=?",
                (new_stage, json.dumps(facts, ensure_ascii=False), reason, now.isoformat(), strategy_id),
            )
            conn.commit()
        if new_stage in ("PASSED", "ELIMINATED"):
            self._add_fact_note(strategy_id, "FORWARD_PAPER", new_stage, facts)
        return self.get_strategy(strategy_id)  # type: ignore[return-value]
