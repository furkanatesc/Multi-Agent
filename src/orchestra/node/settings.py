"""Node process settings from ``ORCHESTRA_NODE_*`` environment variables.

Fails closed (``ConfigError``) when the hub URL is not loopback or a private
LAN address, when the token is shorter than ``MIN_NODE_TOKEN_LENGTH`` after
stripping, or when ``MAX_PARALLEL`` is outside 1..4. Error messages name the
variable, never its value (the token above all).

Only ``localhost`` and IP literals are accepted as hosts: any other name
could resolve to a public address, so it is refused.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PREFIX = "ORCHESTRA_NODE_"
MIN_NODE_TOKEN_LENGTH = 32
MAX_PARALLEL_LIMIT = 4
DEFAULT_MAX_PARALLEL = 2
_ALLOWED_NETS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "::1/128",
    )
)


class ConfigError(Exception):
    """The node configuration is missing or invalid; the node must not start.

    Not a ValueError on purpose: raised inside a validator, it propagates as
    itself instead of becoming a pydantic ValidationError (which would echo
    the input value)."""


def check_hub_url(url: str) -> str:
    """`url` without a trailing slash if it is an http(s) URL to a loopback
    or RFC 1918 host with no credentials, query or fragment."""
    var = f"{PREFIX}HUB_URL"
    parts = urlsplit(url.strip())
    try:
        host = parts.hostname
        parts.port  # noqa: B018 - validates the port
    except ValueError:
        raise ConfigError(f"{var} has an invalid port") from None
    if parts.scheme not in ("http", "https") or not host:
        raise ConfigError(f"{var} must be an http:// or https:// URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigError(f"{var} must not hold credentials, a query or a fragment")
    if host != "localhost":
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if ip is None or not any(
            ip.version == net.version and ip in net for net in _ALLOWED_NETS
        ):
            raise ConfigError(
                f"{var} must be loopback or a private LAN address "
                "(localhost, 127.0.0.0/8, ::1, 10/8, 172.16/12, 192.168/16)"
            )
    return url.strip().rstrip("/")


class NodeSettings(BaseSettings):
    """Process settings of one node; services and their commands come from
    the hub with each claim."""

    model_config = SettingsConfigDict(env_prefix=PREFIX, env_file=None, extra="ignore")

    NAME: str
    HUB_URL: str
    TOKEN: SecretStr
    WORKTREE_ROOT: Path
    RUNTIME: Literal["cli", "sdk"]
    # 2, not 1: with one claim loop an agent that calls ``ask`` on another
    # service of the same node waits for a reply that loop can never
    # produce (the pilot runs three services on one node).
    MAX_PARALLEL: int = DEFAULT_MAX_PARALLEL
    CLAUDE_PATH: str = "claude"
    MODEL: str = ""
    MAX_TURNS: int = 40

    @field_validator("NAME")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v.strip():
            raise ConfigError(f"{PREFIX}NAME is blank")
        return v.strip()

    @field_validator("HUB_URL")
    @classmethod
    def _hub_url(cls, v: str) -> str:
        return check_hub_url(v)

    @field_validator("TOKEN")
    @classmethod
    def _token(cls, v: SecretStr) -> SecretStr:
        token = v.get_secret_value().strip()
        if len(token) < MIN_NODE_TOKEN_LENGTH:
            raise ConfigError(
                f"{PREFIX}TOKEN is too short; use at least "
                f"{MIN_NODE_TOKEN_LENGTH} characters"
            )
        return SecretStr(token)

    @field_validator("MAX_PARALLEL")
    @classmethod
    def _max_parallel(cls, v: int) -> int:
        if not 1 <= v <= MAX_PARALLEL_LIMIT:
            raise ConfigError(f"{PREFIX}MAX_PARALLEL must be 1..{MAX_PARALLEL_LIMIT}")
        return v

    @field_validator("MAX_TURNS")
    @classmethod
    def _max_turns(cls, v: int) -> int:
        if v < 1:
            raise ConfigError(f"{PREFIX}MAX_TURNS must be at least 1")
        return v


def load_settings() -> NodeSettings:
    """Read ``ORCHESTRA_NODE_*``; ConfigError (variable names and pydantic's
    message, never values) if the node must not start."""
    try:
        return NodeSettings()  # type: ignore[call-arg]  # fields come from env
    except ValidationError as exc:
        details = "; ".join(
            f"{PREFIX}{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
            for e in exc.errors()
        )
        raise ConfigError(details) from None
