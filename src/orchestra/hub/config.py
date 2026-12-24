"""``orchestra.yaml``: Pydantic boundary models, loader and domain mapping.

Nodes, services, budgets, prices and redaction patterns are data, never code.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Hashable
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


class NodeCfg(_Strict):
    name: str = Field(min_length=1)
    os: str = Field(min_length=1)
    billing: BillingMode = BillingMode.SUBSCRIPTION


class ServiceCfg(_Strict):
    name: str = Field(min_length=1)
    node: str = Field(min_length=1)
    path: str = Field(min_length=1)
    description: str = ""
    docs: list[str] = Field(default_factory=lambda: ["CLAUDE.md"])
    policy: Policy = Policy.APPROVED
    memory: MemoryScope = MemoryScope.INCLUDE
    tags: list[str] = Field(default_factory=list)


class BudgetCfg(_Strict):
    daily_tokens: int | None = Field(default=None, ge=0)
    daily_usd: float | None = Field(default=None, ge=0)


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
        name: Budget(daily_tokens=b.daily_tokens, daily_usd=b.daily_usd)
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
