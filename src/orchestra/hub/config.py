"""``orchestra.yaml``: Pydantic boundary models, loader and domain mapping.

Nodes, services, budgets, prices and redaction patterns are data, never code.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Hashable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from src.orchestra.adapters.redaction import RuleRedactor
from src.orchestra.core.types import (
    BillingMode,
    MemoryScope,
    Node,
    Policy,
    Service,
    ServiceName,
    StepCategory,
)
from src.orchestra.core.usage import Budget, ModelPrice, PriceTable


class ConfigError(Exception):
    """The hub configuration is missing or invalid; the hub must not start."""


_NO_ANCHORS = "anchors/aliases/merge keys are not supported"
_MERGE_TAG = "tag:yaml.org,2002:merge"


class _Unsupported(yaml.YAMLError):
    """A YAML feature the hub config refuses; carries where it was found."""

    def __init__(self, mark: yaml.Mark | None) -> None:
        super().__init__(_NO_ANCHORS)
        self.line = None if mark is None else mark.line + 1


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys at any level (PyYAML
    silently keeps the last one) and anchors, aliases and merge keys (they
    would hide where a value came from, and merge keys bypass the duplicate
    check)."""

    # Untyped on purpose: the types-PyYAML stub signature of compose_node
    # changed between releases; Any keeps the override valid for both.
    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()  # type: ignore[no-untyped-call]
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise _Unsupported(event.start_mark)
        return super().compose_node(parent, index)

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Hashable, Any]:
        seen: set[Hashable] = set()
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                raise _Unsupported(key_node.start_mark)
            key = self.construct_object(key_node, deep=deep)
            if isinstance(key, Hashable):
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"duplicate key '{key}'", key_node.start_mark
                    )
                seen.add(key)
        return super().construct_mapping(node, deep)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_GLOB_CHARS = frozenset("*?[")


class NodeCfg(_Strict):
    name: str = Field(min_length=1)
    os: str = Field(min_length=1)
    billing: BillingMode = BillingMode.SUBSCRIPTION
    # SHA-256 (lowercase hex) of the node's bearer token; never the token.
    token_sha256: str | None = None

    @field_validator("token_sha256")
    @classmethod
    def _hex64(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("token_sha256 must be 64 lowercase hex characters")
        return value


class ServiceCfg(_Strict):
    name: str = Field(min_length=1)
    node: str = Field(min_length=1)
    path: str = Field(min_length=1)
    description: str = ""
    docs: list[str] = Field(default_factory=lambda: ["CLAUDE.md"])
    policy: Policy = Policy.APPROVED
    memory: MemoryScope = MemoryScope.INCLUDE
    tags: list[str] = Field(default_factory=list)
    # Exact commands the node runs without asking the hub. They bypass the
    # gate's path containment, so no glob is allowed here (``git log*`` would
    # also allow ``git log --output=C:/x``, ``Get-Content *`` any UNC path).
    read_commands: list[str] = Field(default_factory=list)
    action_commands: dict[Literal["restart", "deploy", "send"], list[str]] = Field(
        default_factory=dict
    )
    # Command globs allowed to run without approval under the automatic policy.
    automatic_actions: list[str] = Field(default_factory=list)

    @field_validator("read_commands")
    @classmethod
    def _exact_reads(cls, commands: list[str]) -> list[str]:
        for i, command in enumerate(commands):
            if any(ch in command for ch in _GLOB_CHARS):
                raise ValueError(
                    f"read_commands[{i}] must be an exact command (no * ? [): "
                    "read-listed commands bypass path containment"
                )
            if not command.strip():
                raise ValueError(f"read_commands[{i}] is empty")
        return commands


class BudgetCfg(_Strict):
    daily_tokens: int | None = Field(default=None, ge=0)
    daily_usd: float | None = Field(default=None, ge=0)
    per_request_tokens: int | None = Field(default=None, ge=0)
    per_request_usd: float | None = Field(default=None, ge=0)


class ModelPriceCfg(_Strict):
    input_per_mtok: float = Field(ge=0)
    output_per_mtok: float = Field(ge=0)
    cache_per_mtok: float = Field(ge=0)


class PricesCfg(_Strict):
    version: str = Field(min_length=1)
    models: dict[str, ModelPriceCfg] = Field(default_factory=dict)


class RedactionCfg(_Strict):
    name_patterns: list[str] = Field(default_factory=list)
    allow_list: list[str] = Field(default_factory=list)

    @field_validator("name_patterns")
    @classmethod
    def _compiles(cls, patterns: list[str]) -> list[str]:
        for i, p in enumerate(patterns):
            try:
                re.compile(p)
            except re.error as exc:
                raise ValueError(f"name_patterns[{i}] is not a regex: {exc}") from exc
        return patterns


class OrchestraConfig(_Strict):
    schema_version: Literal[1]
    nodes: list[NodeCfg]
    services: list[ServiceCfg]
    budgets: dict[str, BudgetCfg] = Field(default_factory=dict)
    prices: PricesCfg
    redaction: RedactionCfg = Field(default_factory=RedactionCfg)


def _reference_errors(cfg: OrchestraConfig) -> list[str]:
    errors: list[str] = []
    for kind, names in (
        ("nodes", [n.name for n in cfg.nodes]),
        ("services", [s.name for s in cfg.services]),
    ):
        for name, count in Counter(names).items():
            if count > 1:
                errors.append(f"{kind}: duplicate name '{name}'")
    by_token: dict[str, list[str]] = {}
    for n in cfg.nodes:
        if n.token_sha256 is not None:
            by_token.setdefault(n.token_sha256, []).append(n.name)
    for names in by_token.values():
        if len(names) > 1:
            errors.append(
                "nodes: token_sha256 shared by nodes "
                + ", ".join(f"'{name}'" for name in names)
                + " (each node needs its own token)"
            )
    nodes = {n.name for n in cfg.nodes}
    for i, s in enumerate(cfg.services):
        if s.node not in nodes:
            errors.append(
                f"services[{i}].node: service '{s.name}' is on undeclared node "
                f"'{s.node}'"
            )
    services = {s.name for s in cfg.services}
    for name in cfg.budgets:
        if name not in services:
            errors.append(f"budgets.{name}: budget for unknown service '{name}'")
    return errors


def load_config(path: Path) -> OrchestraConfig:
    """Load and validate ``orchestra.yaml``; ConfigError names path and field."""
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)
    except FileNotFoundError as exc:
        raise ConfigError(f"{path}: config file not found") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path}: must be UTF-8 ({exc})") from exc
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read config file: {exc}") from exc
    except _Unsupported as exc:
        raise ConfigError(f"{path}: line {exc.line}: {_NO_ANCHORS}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    try:
        cfg = OrchestraConfig.model_validate(raw)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors()
        )
        raise ConfigError(f"{path}: {details}") from exc
    errors = _reference_errors(cfg)
    if errors:
        raise ConfigError(f"{path}: " + "; ".join(errors))
    return cfg


def to_domain(
    cfg: OrchestraConfig,
) -> tuple[
    list[Node], list[Service], dict[ServiceName, Budget], PriceTable, RuleRedactor
]:
    nodes = [Node(name=n.name, os=n.os, billing=n.billing) for n in cfg.nodes]
    services = [
        Service(
            name=s.name,
            node=s.node,
            path=s.path,
            description=s.description,
            docs=tuple(s.docs),
            policy=s.policy,
            memory=s.memory,
            tags=tuple(s.tags),
        )
        for s in cfg.services
    ]
    budgets = {
        name: Budget(
            daily_tokens=b.daily_tokens,
            daily_usd=b.daily_usd,
            per_request_tokens=b.per_request_tokens,
            per_request_usd=b.per_request_usd,
        )
        for name, b in cfg.budgets.items()
    }
    prices = PriceTable(
        version=cfg.prices.version,
        models={
            model: ModelPrice(p.input_per_mtok, p.output_per_mtok, p.cache_per_mtok)
            for model, p in cfg.prices.models.items()
        },
    )
    redactor = RuleRedactor(cfg.redaction.name_patterns, cfg.redaction.allow_list)
    return nodes, services, budgets, prices, redactor


@dataclass(frozen=True)
class ServiceCommands:
    """Command globs configured for one service (data, from ``orchestra.yaml``)."""

    read: tuple[str, ...] = ()
    actions: Mapping[StepCategory, tuple[str, ...]] = field(default_factory=dict)
    automatic: tuple[str, ...] = ()


class HubConfigView:
    """Read-only lookups over a validated config (commands, node token hashes)."""

    def __init__(self, cfg: OrchestraConfig) -> None:
        self._services = {s.name: s for s in cfg.services}
        self._nodes = {n.name: n for n in cfg.nodes}

    def service_commands(self, name: ServiceName) -> ServiceCommands:
        svc = self._services.get(name)
        if svc is None:
            return ServiceCommands()
        return ServiceCommands(
            read=tuple(svc.read_commands),
            actions={
                StepCategory(cat): tuple(cmds)
                for cat, cmds in svc.action_commands.items()
            },
            automatic=tuple(svc.automatic_actions),
        )

    def node_token_hash(self, node: str) -> str | None:
        cfg = self._nodes.get(node)
        return None if cfg is None else cfg.token_sha256
