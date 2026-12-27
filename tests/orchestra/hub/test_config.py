"""orchestra.yaml loading: boundary models, ConfigError messages, to_domain."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from src.orchestra.core.types import (
    BillingMode,
    MemoryScope,
    Policy,
    StepCategory,
    Usage,
)
from src.orchestra.core.usage import Budget
from src.orchestra.hub.config import ConfigError, HubConfigView, load_config, to_domain
from src.orchestra.hub.settings import HubSettings

REPO = Path(__file__).resolve().parents[3]
EXAMPLE = REPO / "orchestra.example.yaml"

VALID = """\
schema_version: 1
nodes:
  - name: node-1
    os: linux
  - name: node-2
    os: windows
    billing: api
services:
  - name: svc-a
    node: node-1
    path: /srv/svc-a
    policy: automatic
    memory: exclude
    docs: [CLAUDE.md, README.md]
    tags: [core]
  - name: svc-b
    node: node-2
    path: C:/svc-b
budgets:
  svc-a:
    daily_tokens: 1000
  svc-b:
    daily_usd: 2.5
prices:
  version: "2026-12"
  models:
    model-x:
      input_per_mtok: 3.0
      output_per_mtok: 15.0
      cache_per_mtok: 0.3
redaction:
  name_patterns: ["Ayşe\\\\s+Yılmaz"]
  allow_list: [Ankara]
"""


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "orchestra.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_example_file_loads() -> None:
    cfg = load_config(EXAMPLE)
    assert len(cfg.nodes) == 2
    assert [s.name for s in cfg.services] == ["svc-a", "svc-b", "svc-c"]


def test_valid_config_loads(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, VALID))
    assert cfg.schema_version == 1
    assert cfg.prices.version == "2026-12"


def test_to_domain_maps_enums_budgets_prices_redaction(tmp_path: Path) -> None:
    nodes, services, budgets, prices, redactor = to_domain(
        load_config(_write(tmp_path, VALID))
    )
    by_name = {s.name: s for s in services}
    assert by_name["svc-a"].policy is Policy.AUTOMATIC
    assert by_name["svc-a"].memory is MemoryScope.EXCLUDE
    assert by_name["svc-a"].docs == ("CLAUDE.md", "README.md")
    assert by_name["svc-a"].tags == ("core",)
    assert by_name["svc-b"].policy is Policy.APPROVED  # default
    assert by_name["svc-b"].memory is MemoryScope.INCLUDE  # default
    assert by_name["svc-b"].docs == ("CLAUDE.md",)  # default
    billing = {n.name: n.billing for n in nodes}
    assert billing == {"node-1": BillingMode.SUBSCRIPTION, "node-2": BillingMode.API}
    assert budgets == {
        "svc-a": Budget(daily_tokens=1000),
        "svc-b": Budget(daily_usd=2.5),
    }
    priced = prices.price(Usage(input_tokens=1_000_000, model="model-x"))
    assert priced.cost_usd == 3.0
    out = redactor.redact("Ayşe Yılmaz Ankara'da")
    assert out.text == "[AD] Ankara'da"


def _bad(tmp_path: Path, text: str) -> str:
    p = _write(tmp_path, text)
    with pytest.raises(ConfigError) as exc:
        load_config(p)
    msg = str(exc.value)
    assert str(p) in msg
    return msg


def test_missing_file_raises(tmp_path: Path) -> None:
    p = tmp_path / "nope.yaml"
    with pytest.raises(ConfigError) as exc:
        load_config(p)
    assert str(p) in str(exc.value)


def test_invalid_yaml_raises(tmp_path: Path) -> None:
    msg = _bad(tmp_path, "nodes: [unclosed\n")
    assert "yaml" in msg.lower()


def test_non_mapping_yaml_raises(tmp_path: Path) -> None:
    _bad(tmp_path, "- just\n- a list\n")


def test_non_utf8_file_raises(tmp_path: Path) -> None:
    p = tmp_path / "orchestra.yaml"
    p.write_bytes(VALID.encode("cp1254"))  # "ş" in the redaction pattern
    with pytest.raises(ConfigError) as exc:
        load_config(p)
    assert str(p) in str(exc.value)
    assert "must be UTF-8" in str(exc.value)


def test_duplicate_top_level_key_raises(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID + "services: []\n")
    assert "duplicate key 'services'" in msg
    assert "line" in msg


def test_duplicate_nested_key_raises(tmp_path: Path) -> None:
    text = VALID.replace("budgets:\n", "budgets:\n  svc-a:\n    daily_tokens: 5\n")
    msg = _bad(tmp_path, text)
    assert "duplicate key 'svc-a'" in msg
    assert "line" in msg


def test_unknown_key_raises_naming_it(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID.replace("    policy: automatic", "    polcy: automatic"))
    assert "polcy" in msg


def test_unknown_top_level_key_raises(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID + "extra_section: 1\n")
    assert "extra_section" in msg


def test_service_on_undeclared_node_raises(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID.replace("    node: node-2", "    node: node-9"))
    assert "node" in msg
    assert "node-9" in msg
    assert "svc-b" in msg


def test_budget_for_unknown_service_raises(tmp_path: Path) -> None:
    msg = _bad(
        tmp_path, VALID.replace("  svc-b:\n    daily_usd", "  svc-z:\n    daily_usd")
    )
    assert "budgets" in msg
    assert "svc-z" in msg


def test_duplicate_service_raises(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID.replace("  - name: svc-b\n", "  - name: svc-a\n"))
    assert "duplicate" in msg
    assert "svc-a" in msg


def test_policy_enum_is_case_sensitive(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID.replace("policy: automatic", 'policy: "Approved"'))
    assert "policy" in msg


def test_wrong_schema_version_raises(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID.replace("schema_version: 1", "schema_version: 2"))
    assert "schema_version" in msg


def test_missing_prices_raises(tmp_path: Path) -> None:
    head, _, tail = VALID.partition("prices:")
    _, _, rest = tail.partition("redaction:")
    msg = _bad(tmp_path, head + "redaction:" + rest)
    assert "prices" in msg


def test_invalid_redaction_pattern_raises(tmp_path: Path) -> None:
    msg = _bad(tmp_path, VALID.replace('["Ayşe\\\\s+Yılmaz"]', '["(unclosed"]'))
    assert "name_patterns" in msg


def test_embed_dim_matches_migration() -> None:
    from src.orchestra.adapters.postgres import models

    spec = importlib.util.spec_from_file_location(
        "migration_003", REPO / "alembic" / "versions" / "003_orchestra.py"
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert HubSettings(_env_file=None).EMBED_DIM == 384
    assert migration.EMBED_DIM == HubSettings(_env_file=None).EMBED_DIM
    assert models.EMBED_DIM == HubSettings(_env_file=None).EMBED_DIM


@pytest.mark.parametrize(
    ("text", "line"),
    [
        (VALID.replace("  - name: node-1\n", "  - &n1\n    name: node-1\n"), 3),
        (
            VALID.replace(
                "  - name: svc-b\n    node: node-2\n",
                "  - &b\n    name: svc-b\n    node: node-2\n",
            )
            + "extra: *b\n",
            None,
        ),
        (
            VALID.replace(
                "  svc-b:\n    daily_usd: 2.5\n", "  svc-b:\n    <<: {daily_usd: 2.5}\n"
            ),
            None,
        ),
    ],
    ids=["anchor", "alias", "merge-key"],
)
def test_anchors_aliases_merge_keys_rejected(
    tmp_path: Path, text: str, line: int | None
) -> None:
    msg = _bad(tmp_path, text)
    assert "anchors/aliases/merge keys are not supported" in msg
    assert "line " in msg
    assert "constructor" not in msg
    if line is not None:
        assert f"line {line}" in msg


def test_example_documents_no_anchors() -> None:
    assert "anchors/aliases/merge keys are not supported" in EXAMPLE.read_text(
        encoding="utf-8"
    )


HEX = "a" * 64


def test_bad_token_sha256_names_the_node(tmp_path: Path) -> None:
    for bad in ("abc", "A" * 64, "g" * 64):
        text = VALID.replace(
            "  - name: node-1\n    os: linux\n",
            f'  - name: node-1\n    os: linux\n    token_sha256: "{bad}"\n',
        )
        msg = _bad(tmp_path, text)
        assert "token_sha256" in msg and "nodes.0" in msg


def test_unknown_action_category_raises(tmp_path: Path) -> None:
    text = VALID.replace(
        "    tags: [core]\n",
        '    tags: [core]\n    action_commands:\n      reboot: ["x"]\n',
    )
    assert "reboot" in _bad(tmp_path, text)


def test_command_config_and_view(tmp_path: Path) -> None:
    text = VALID.replace(
        "  - name: node-1\n    os: linux\n",
        f"  - name: node-1\n    os: linux\n    token_sha256: {HEX}\n",
    ).replace(
        "    tags: [core]\n",
        "    tags: [core]\n"
        '    read_commands: ["git log -n 20 --oneline"]\n'
        "    action_commands:\n"
        '      restart: ["Restart-Service *"]\n'
        '    automatic_actions: ["git status"]\n',
    )
    cfg = load_config(_write(tmp_path, text))
    view = HubConfigView(cfg)
    cmds = view.service_commands("svc-a")
    assert cmds.read == ("git log -n 20 --oneline",)
    assert cmds.actions == {StepCategory.RESTART: ("Restart-Service *",)}
    assert cmds.automatic == ("git status",)
    empty = view.service_commands("svc-b")
    assert empty.read == () and dict(empty.actions) == {} and empty.automatic == ()
    assert view.service_commands("nope") == empty
    assert view.node_token_hash("node-1") == HEX
    assert view.node_token_hash("node-2") is None
    assert view.node_token_hash("nope") is None


@pytest.mark.parametrize(
    "pattern", ["git log*", "Get-Content *", "git status?", "git [a]", "*", "  "]
)
def test_read_commands_must_be_exact(tmp_path: Path, pattern: str) -> None:
    text = VALID.replace(
        "    tags: [core]\n",
        f'    tags: [core]\n    read_commands: ["git status", "{pattern}"]\n',
    )
    message = _bad(tmp_path, text)
    assert "read_commands[1]" in message


def test_action_commands_may_keep_globs(tmp_path: Path) -> None:
    text = VALID.replace(
        "    tags: [core]\n",
        "    tags: [core]\n"
        '    action_commands:\n      restart: ["Restart-Service *"]\n'
        '    automatic_actions: ["pytest*"]\n',
    )
    load_config(_write(tmp_path, text))


def test_two_nodes_with_one_token_are_refused(tmp_path: Path) -> None:
    text = VALID.replace(
        "  - name: node-1\n    os: linux\n",
        f"  - name: node-1\n    os: linux\n    token_sha256: {HEX}\n",
    ).replace(
        "  - name: node-2\n",
        f"  - name: node-2\n    token_sha256: {HEX}\n",
    )
    message = _bad(tmp_path, text)
    assert "token_sha256" in message and "'node-1'" in message
    assert "'node-2'" in message and HEX not in message


def test_per_request_budgets_round_trip(tmp_path: Path) -> None:
    text = VALID.replace(
        "    daily_tokens: 1000\n",
        "    daily_tokens: 1000\n"
        "    per_request_tokens: 50\n"
        "    per_request_usd: 0.5\n",
    )
    _, _, budgets, _, _ = to_domain(load_config(_write(tmp_path, text)))
    assert budgets["svc-a"] == Budget(
        daily_tokens=1000, per_request_tokens=50, per_request_usd=0.5
    )


def test_example_file_has_command_examples() -> None:
    cfg = load_config(EXAMPLE)
    svc = next(s for s in cfg.services if s.read_commands)
    assert "git status" in svc.read_commands
    assert svc.action_commands["restart"] == ["Restart-Service *"]
