"""Configurable AI ModelProvider adapters (Gemini, OpenAI-compat, Anthropic, Ollama, Mock)."""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from aqts_strategy.builtins import build_default_registry

SECRET_REDACT_RE = re.compile(r"(sk-[A-Za-z0-9]{10,}|ghp_[A-Za-z0-9]{10,}|AIza[0-9A-Za-z\-_]{20,})")
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
FORBIDDEN_PAYLOAD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bTradeContext\b"),
    re.compile(r"\bsubmit_order_live\b"),
    re.compile(r"\blongport\b", re.IGNORECASE),
    re.compile(r"\blongbridge\b", re.IGNORECASE),
    re.compile(r"\bos\.system\b"),
    re.compile(r"\bsubprocess\b"),
    re.compile(r"\b__import__\b"),
    re.compile(r"\bimportlib\b"),
    re.compile(r"(?<![A-Za-z0-9_])eval(?![A-Za-z0-9_])"),
    re.compile(r"(?<![A-Za-z0-9_])exec(?![A-Za-z0-9_])"),
)


def redact_sensitive_text(text: str) -> str:
    return SECRET_REDACT_RE.sub("***REDACTED***", text)


@dataclass(frozen=True)
class ModelConfig:
    provider: str  # mock | ollama | gemini | openai_compat | anthropic
    model_name: str
    base_url: str = ""
    api_key_env: str = ""
    timeout_seconds: int = 30
    max_retries: int = 2
    max_tokens_budget: int = 50_000
    max_cost_usd_budget: float = 0.0
    allow_paid_api: bool = False


@dataclass(frozen=True)
class ModelResponse:
    provider: str
    model_name: str
    content: str
    structured_json: dict[str, object]
    tokens_used: int
    is_mock: bool


@runtime_checkable
class ModelProvider(Protocol):
    provider_name: str

    def generate_structured(self, role: str, prompt: str) -> ModelResponse: ...


@dataclass
class MockModelProvider:
    """Goal-aware deterministic mock provider for offline testing (clearly marked is_mock=True)."""

    provider_name: str = "mock_offline_provider"
    max_calls_budget: int = 100
    call_log: list[dict[str, str]] = field(default_factory=list)

    def generate_structured(self, role: str, prompt: str) -> ModelResponse:
        if len(self.call_log) >= self.max_calls_budget:
            raise RuntimeError("AI model call budget exhausted.")
        safe_prompt = redact_sensitive_text(prompt)
        self.call_log.append(
            {
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "role": role,
                "prompt_preview": safe_prompt[:100],
            }
        )
        p_low = safe_prompt.lower()
        proposals: list[dict[str, object]] = []
        if "均值回归" in safe_prompt or "rsi" in p_low or "mean reversion" in p_low:
            proposals = [
                {
                    "strategy_id": "rsi_mean_reversion",
                    "params": {"period": 14, "oversold": "30", "overbought": "70"},
                },
                {
                    "strategy_id": "rsi_mean_reversion",
                    "params": {"period": 10, "oversold": "25", "overbought": "75"},
                },
                {"strategy_id": "buy_and_hold", "params": {}},
            ]
        elif "突破" in safe_prompt or "donchian" in p_low or "breakout" in p_low:
            proposals = [
                {
                    "strategy_id": "donchian_breakout",
                    "params": {"entry_period": 20, "exit_period": 10},
                },
                {
                    "strategy_id": "donchian_breakout",
                    "params": {"entry_period": 15, "exit_period": 8},
                },
                {"strategy_id": "sma_crossover", "params": {"fast": 5, "slow": 15}},
            ]
        elif (
            "轮动" in safe_prompt or "etf" in p_low or "动量" in safe_prompt or "momentum" in p_low
        ):
            proposals = [
                {"strategy_id": "etf_rotation", "params": {"lookback": 15}},
                {"strategy_id": "momentum_rotation", "params": {"lookback": 10}},
                {"strategy_id": "risk_adjusted_momentum", "params": {"lookback": 15}},
            ]
        else:
            proposals = [
                {"strategy_id": "sma_crossover", "params": {"fast": 5, "slow": 15}},
                {"strategy_id": "ma_macd", "params": {"fast_ma": 10, "slow_ma": 25}},
                {
                    "strategy_id": "rsi_mean_reversion",
                    "params": {"period": 14, "oversold": "30", "overbought": "70"},
                },
            ]

        return ModelResponse(
            provider=self.provider_name,
            model_name="mock-goal-driven-v2",
            content=f"[{role}] MOCK_MODE structured plan generated for goal.",
            structured_json={
                "role": role,
                "mode": "MOCK_MODE",
                "hypothesis": f"Evaluate {len(proposals)} registered candidates (IS/OOS/2x).",
                "proposals": proposals,
            },
            tokens_used=160,
            is_mock=True,
        )


@dataclass
class ConfigurableHttpModelAdapter:
    """Unified adapter for Gemini, OpenAI-compat, Anthropic, and Ollama (fail-closed if unauth)."""

    config: ModelConfig
    tokens_spent: int = 0

    @property
    def provider_name(self) -> str:
        return self.config.provider

    def build_request_payload(self, role: str, prompt: str) -> dict[str, object]:
        """Construct provider-specific request payload without sending network traffic."""
        safe = redact_sensitive_text(prompt)
        if self.config.provider == "gemini":
            return {
                "endpoint": self.config.base_url
                or (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{self.config.model_name}:generateContent"
                ),
                "body": {"contents": [{"parts": [{"text": f"[{role}] {safe}"}]}]},
            }
        if self.config.provider == "anthropic":
            return {
                "endpoint": self.config.base_url or "https://api.anthropic.com/v1/messages",
                "body": {
                    "model": self.config.model_name,
                    "max_tokens": 1024,
                    "messages": [{"role": "user", "content": f"[{role}] {safe}"}],
                },
            }
        if self.config.provider == "ollama":
            return {
                "endpoint": self.config.base_url or "http://127.0.0.1:11434/api/generate",
                "body": {
                    "model": self.config.model_name,
                    "prompt": f"[{role}] {safe}",
                    "stream": False,
                },
            }
        return {
            "endpoint": self.config.base_url or "https://api.openai.com/v1/chat/completions",
            "body": {
                "model": self.config.model_name,
                "messages": [
                    {"role": "system", "content": role},
                    {"role": "user", "content": safe},
                ],
            },
        }

    def generate_structured(self, role: str, prompt: str) -> ModelResponse:
        if self.config.provider in ("gemini", "openai_compat", "anthropic"):
            if not self.config.allow_paid_api:
                raise PermissionError(
                    f"Cloud provider {self.config.provider!r} is fail-closed "
                    "(allow_paid_api=False)."
                )
            if not self.config.api_key_env or not os.environ.get(self.config.api_key_env):
                raise PermissionError(
                    f"Missing API key environment variable: {self.config.api_key_env!r}"
                )
        raise RuntimeError(
            f"Live HTTP transport for {self.config.provider!r} is disabled in offline sandbox; "
            "configure local Ollama or authorized cloud key in your own environment."
        )


# Backward-compatible aliases
class LocalModelAdapter(ConfigurableHttpModelAdapter):
    def __init__(self, model_name: str = "qwen2.5:14b") -> None:
        super().__init__(ModelConfig(provider="ollama", model_name=model_name))


class CloudModelAdapter(ConfigurableHttpModelAdapter):
    def __init__(self, provider: str = "gemini", model_name: str = "gemini-2.5-pro") -> None:
        super().__init__(
            ModelConfig(provider=provider, model_name=model_name, allow_paid_api=False)
        )


def _assert_loopback_endpoint(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in LOOPBACK_HOSTS:
        raise PermissionError(
            "LoopbackOllamaAdapter strictly allows loopback hosts "
            f"(127.0.0.1, localhost, ::1) over http/https; got {url!r}."
        )
    return url


def _scan_payload_for_injection(value: object) -> None:
    if isinstance(value, str):
        for pat in FORBIDDEN_PAYLOAD_PATTERNS:
            if pat.search(value):
                raise ValueError(f"Unsafe payload keyword matched pattern {pat.pattern!r}.")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            _scan_payload_for_injection(k)
            _scan_payload_for_injection(v)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _scan_payload_for_injection(item)


def validate_structured_proposals(
    payload: object, allowed_strategies: Collection[str] | None = None
) -> list[dict[str, object]]:
    """Validate structured model proposal JSON against injection keywords and whitelist."""
    _scan_payload_for_injection(payload)
    if not isinstance(payload, dict):
        raise ValueError("Structured model payload must be a JSON object.")
    raw_proposals = payload.get("proposals")
    if not isinstance(raw_proposals, list):
        raise ValueError("Structured model payload must include a 'proposals' list.")

    allowed = (
        frozenset(allowed_strategies)
        if allowed_strategies is not None
        else frozenset(build_default_registry().list_ids())
    )
    validated: list[dict[str, object]] = []
    for idx, item in enumerate(raw_proposals):
        if not isinstance(item, dict):
            raise ValueError(f"Proposal[{idx}] must be a JSON object.")
        sid = item.get("strategy_id")
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError(f"Proposal[{idx}] missing valid 'strategy_id'.")
        if sid not in allowed:
            raise ValueError(f"Non-whitelisted strategy_id {sid!r} in proposal[{idx}].")
        raw_params = item.get("params", {})
        if not isinstance(raw_params, dict):
            raise ValueError(f"Proposal[{idx}].params must be a JSON object.")
        clean_params: dict[str, object] = {}
        for pk, pv in raw_params.items():
            if not isinstance(pk, str):
                raise ValueError(f"Proposal[{idx}] parameter key must be str.")
            if pv is not None and not isinstance(pv, (str, int, float, bool)):
                raise ValueError(f"Proposal[{idx}] parameter {pk!r} must be a scalar primitive.")
            clean_params[pk] = pv
        validated.append({"strategy_id": sid, "params": clean_params})
    return validated


class LoopbackOllamaAdapter(ConfigurableHttpModelAdapter):
    """Fail-safe local loopback-only Ollama HTTP adapter with strict JSON & budget guards."""

    def __init__(
        self,
        config: ModelConfig | None = None,
        *,
        model_name: str = "qwen2.5:14b",
        base_url: str = DEFAULT_OLLAMA_URL,
        timeout_seconds: int = 30,
        max_tokens_budget: int = 50_000,
        max_calls_budget: int = 100,
        allowed_strategies: Collection[str] | None = None,
    ) -> None:
        if config is None:
            resolved_config = ModelConfig(
                provider="ollama",
                model_name=model_name,
                base_url=base_url,
                timeout_seconds=timeout_seconds,
                max_tokens_budget=max_tokens_budget,
            )
        else:
            resolved_config = config
        if resolved_config.provider != "ollama":
            raise PermissionError(
                "LoopbackOllamaAdapter requires provider='ollama', "
                f"got {resolved_config.provider!r}."
            )
        if resolved_config.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_calls_budget <= 0:
            raise ValueError("max_calls_budget must be positive")
        endpoint = resolved_config.base_url or DEFAULT_OLLAMA_URL
        _assert_loopback_endpoint(endpoint)
        super().__init__(config=resolved_config, tokens_spent=0)
        self.max_calls_budget = max_calls_budget
        self.calls_made = 0
        self.allowed_strategies = (
            frozenset(allowed_strategies) if allowed_strategies is not None else None
        )

    def _fallback_hold(self, role: str, error: str) -> ModelResponse:
        safe_err = redact_sensitive_text(error)
        payload: dict[str, object] = {
            "role": role,
            "mode": "LOCAL_OLLAMA_FALLBACK_HOLD",
            "action": "HOLD",
            "proposals": [],
            "error": safe_err,
        }
        return ModelResponse(
            provider=self.provider_name,
            model_name=self.config.model_name,
            content=f"[{role}] LOCAL_OLLAMA_FALLBACK_HOLD: {safe_err}",
            structured_json=payload,
            tokens_used=0,
            is_mock=False,
        )

    def generate_structured(self, role: str, prompt: str) -> ModelResponse:
        endpoint = self.config.base_url or DEFAULT_OLLAMA_URL
        _assert_loopback_endpoint(endpoint)
        if self.calls_made >= self.max_calls_budget:
            raise RuntimeError("Local Ollama call budget exhausted.")
        if self.tokens_spent >= self.config.max_tokens_budget:
            raise RuntimeError("Local Ollama token budget exhausted.")

        req_spec = self.build_request_payload(role, prompt)
        body_bytes = json.dumps(req_spec["body"], ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310 - scheme & loopback host enforced above
            endpoint,
            data=body_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        self.calls_made += 1

        try:
            with urllib.request.urlopen(  # noqa: S310 - scheme & loopback host enforced above
                request, timeout=self.config.timeout_seconds
            ) as resp:
                raw_bytes = resp.read()
            raw_text = raw_bytes.decode("utf-8")
            outer = json.loads(raw_text)
            if not isinstance(outer, dict):
                raise ValueError("Ollama HTTP response must be a JSON object.")
            _scan_payload_for_injection(outer)

            if "proposals" in outer:
                candidate: object = outer
            elif "response" in outer:
                inner = outer["response"]
                if isinstance(inner, str):
                    candidate = json.loads(inner)
                elif isinstance(inner, dict):
                    candidate = inner
                else:
                    raise ValueError("Ollama 'response' field must be JSON string or object.")
            else:
                raise ValueError("Ollama response missing 'proposals' or 'response' payload.")

            proposals = validate_structured_proposals(candidate, self.allowed_strategies)
            raw_prompt_tokens = outer.get("prompt_eval_count", 0)
            raw_eval_tokens = outer.get("eval_count", 0)
            raw_total_tokens = outer.get("tokens_used", 0)
            tokens_used = (
                int(raw_total_tokens)
                if isinstance(raw_total_tokens, int)
                and not isinstance(raw_total_tokens, bool)
                and raw_total_tokens > 0
                else (
                    (
                        int(raw_prompt_tokens)
                        if isinstance(raw_prompt_tokens, int)
                        and not isinstance(raw_prompt_tokens, bool)
                        else 0
                    )
                    + (
                        int(raw_eval_tokens)
                        if isinstance(raw_eval_tokens, int)
                        and not isinstance(raw_eval_tokens, bool)
                        else 0
                    )
                )
            )
            if tokens_used <= 0:
                tokens_used = max(1, len(raw_text) // 4)
        except (
            TimeoutError,
            OSError,
            urllib.error.URLError,
            http.client.HTTPException,
            json.JSONDecodeError,
            UnicodeDecodeError,
            ValueError,
        ) as exc:
            return self._fallback_hold(role, str(exc))

        if self.tokens_spent + tokens_used > self.config.max_tokens_budget:
            raise RuntimeError("Local Ollama token budget exhausted.")
        self.tokens_spent += tokens_used

        action = (
            str(candidate.get("action", "PROPOSE"))
            if isinstance(candidate, dict) and candidate.get("action") is not None
            else "PROPOSE"
        )
        hypothesis = (
            str(candidate.get("hypothesis", ""))
            if isinstance(candidate, dict) and candidate.get("hypothesis") is not None
            else ""
        )
        structured: dict[str, object] = {
            "role": role,
            "mode": "LOCAL_OLLAMA",
            "action": action,
            "hypothesis": hypothesis,
            "proposals": proposals,
        }
        return ModelResponse(
            provider=self.provider_name,
            model_name=self.config.model_name,
            content=redact_sensitive_text(json.dumps(structured, ensure_ascii=False)),
            structured_json=structured,
            tokens_used=tokens_used,
            is_mock=False,
        )
