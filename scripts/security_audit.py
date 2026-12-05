"""Static AST security & module boundary scanner for read-only & domain isolation enforcement."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = (REPO_ROOT / "packages", REPO_ROOT / "apps", REPO_ROOT / "scripts")
CONFIG_DIR = REPO_ROOT / "config"

FORBIDDEN_TRADE_MODULES = {"longport", "longbridge"}
FORBIDDEN_TRADE_SYMBOLS = {"TradeContext", "submit_order_live", "longport", "longbridge"}
FORBIDDEN_LLM_PACKAGES = {
    "openai",
    "anthropic",
    "google.genai",
    "google.generativeai",
    "langchain",
    "langgraph",
    "litellm",
    "vllm",
}
SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)
FORBIDDEN_DOMAIN_URL_PATTERNS = (
    re.compile(r"(?:https?|wss?)://[^\s'\"`]*ai4trade\.ai\b", re.IGNORECASE),
)


def _matches_module_prefix(name: str, blocked: set[str]) -> bool:
    return any(name == pkg or name.startswith(pkg + ".") for pkg in blocked)


def scan_source(source: str, rel: Path) -> list[str]:
    """AST + regex security scan for a single Python source string (AUDIT2-004 hardened)."""
    violations: list[str] = []
    tree = ast.parse(source, filename=str(rel))
    in_trading_os = (
        len(rel.parts) >= 2 and rel.parts[0] == "packages" and rel.parts[1] == "trading_os"
    )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _matches_module_prefix(alias.name, FORBIDDEN_TRADE_MODULES) or (
                    alias.name in FORBIDDEN_TRADE_SYMBOLS
                ):
                    violations.append(f"{rel}: forbidden import {alias.name}")
                if in_trading_os and _matches_module_prefix(alias.name, FORBIDDEN_LLM_PACKAGES):
                    violations.append(f"{rel}: trading_os must not import LLM {alias.name}")

        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if _matches_module_prefix(mod, FORBIDDEN_TRADE_MODULES):
                violations.append(f"{rel}: forbidden from-import module {mod}")
            for alias in node.names:
                if alias.name in FORBIDDEN_TRADE_SYMBOLS:
                    violations.append(f"{rel}: forbidden import {mod}.{alias.name}")
                if in_trading_os and _matches_module_prefix(mod, FORBIDDEN_LLM_PACKAGES):
                    violations.append(f"{rel}: trading_os must not import LLM {mod}")

        elif isinstance(node, ast.Call):
            # Catch dynamic imports: importlib.import_module(...) and __import__(...)
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr

            if fn_name in ("import_module", "__import__") and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    target = arg0.value
                    if _matches_module_prefix(target, FORBIDDEN_TRADE_MODULES):
                        violations.append(f"{rel}: forbidden dynamic import {target!r}")
                    if in_trading_os and _matches_module_prefix(target, FORBIDDEN_LLM_PACKAGES):
                        violations.append(
                            f"{rel}: trading_os must not dynamically import LLM {target!r}"
                        )

            # Catch indirect getattr(..., "TradeContext") / getattr(..., "submit_order_live")
            if fn_name == "getattr" and len(node.args) >= 2:
                attr_arg = node.args[1]
                if isinstance(attr_arg, ast.Constant) and attr_arg.value in FORBIDDEN_TRADE_SYMBOLS:
                    violations.append(f"{rel}: forbidden indirect getattr {attr_arg.value!r}")

        elif isinstance(node, ast.Attribute):
            if node.attr in ("TradeContext", "submit_order_live"):
                violations.append(f"{rel}: forbidden attribute reference .{node.attr}")

    for pat in SECRET_PATTERNS:
        if pat.search(source):
            violations.append(f"{rel}: potential secret pattern matched {pat.pattern}")

    for pat in FORBIDDEN_DOMAIN_URL_PATTERNS:
        if pat.search(source):
            violations.append(f"{rel}: forbidden external domain URL matched {pat.pattern}")

    return violations


def scan_repository() -> list[str]:
    violations: list[str] = []
    self_path = Path(__file__).resolve()
    for base_dir in SCAN_DIRS:
        if not base_dir.exists():
            continue
        for py_file in sorted(base_dir.rglob("*.py")):
            if py_file.resolve() == self_path:
                continue
            rel = py_file.relative_to(REPO_ROOT)
            source = py_file.read_text(encoding="utf-8")
            violations.extend(scan_source(source, rel))

    for cfg_file in sorted(CONFIG_DIR.rglob("*")):
        if cfg_file.is_file():
            text = cfg_file.read_text(encoding="utf-8")
            rel = cfg_file.relative_to(REPO_ROOT)
            for pat in SECRET_PATTERNS:
                if pat.search(text):
                    violations.append(f"{rel}: potential secret in config")
            if "allow_live_trading: true" in text.lower():
                violations.append(f"{rel}: allow_live_trading must be false in V0.1")

    return violations


def main() -> int:
    violations = scan_repository()
    if violations:
        for v in violations:
            print(f"SECURITY_VIOLATION: {v}")
        return 1
    print("SECURITY_AUDIT_PASSED: 0 violations across packages/, apps/, scripts/, and config/.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
