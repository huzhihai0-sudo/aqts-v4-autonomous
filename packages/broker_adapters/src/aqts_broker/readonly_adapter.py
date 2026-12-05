"""Broker capability declaration strictly excluding trade write operations in V0.1."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReadonlyBrokerCapabilities:
    adapter_name: str
    supports_quote_read: bool = True
    supports_order_submit: bool = False
    supports_order_cancel: bool = False
    supports_fund_write: bool = False

    def __post_init__(self) -> None:
        if self.supports_order_submit or self.supports_order_cancel or self.supports_fund_write:
            raise PermissionError("V0.1 broker adapters must be strictly read-only.")
