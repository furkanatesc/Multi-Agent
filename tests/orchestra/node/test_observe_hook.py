from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from src.orchestra.core.types import Policy
from src.orchestra.node import observe_hook
from src.orchestra.node.models import ServiceInfo
from src.orchestra.node.ports import HubUnavailable

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Rec:
    def __init__(self, *, fail: Exception | None = None, block: bool = False) -> None:
        self.externals: list[dict[str, Any]] = []
        self.fail = fail
        self.block = threading.Event() if block else None
        self.closed = False

    def services(self) -> list[ServiceInfo]:
        return [
            ServiceInfo("svc-a", "n1", "d", Policy.APPROVED, "C:/repos/svc-a"),
            ServiceInfo("svc-b", "n1", "d", Policy.APPROVED, "C:/repos/svc-b"),
        ]

    def post_external(self, **kw: Any) -> None:
        if self.block is not None:
            self.block.wait(30)
        if self.fail is not None:
            raise self.fail
        self.externals.append(kw)

    def close(self) -> None:
        self.closed = True


def run(
    event: Any,
    rec: Rec | None,
    *,
    raw: bytes | None = None,
    timeout: float = 3.0,
) -> tuple[int, bytes, bytes]:
    out, err = io.BytesIO(), io.BytesIO()
    data = raw if raw is not None else json.dumps(event).encode("utf-8")
    code = observe_hook.main(
        stdin=io.BytesIO(data),
        stdout=out,
        stderr=err,
        env={},
        timeout=timeout,
        clock=lambda: NOW,
        transport_factory=(lambda: rec) if rec is not None else (lambda: None),
    )
    return code, out.getvalue(), err.getvalue()


def out_event(to: str = "svc-b", message: str = "merhaba dünya") -> dict[str, Any]:
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "SendMessage",
        "tool_input": {"to": to, "message": message},
        "cwd": "C:/repos/svc-a/src",
    }


def in_event(prompt: str, cwd: str = "C:/repos/svc-a") -> dict[str, Any]:
    return {"hook_event_name": "UserPromptSubmit", "prompt": prompt, "cwd": cwd}


def test_out_posts_exactly_the_n6_fields() -> None:
    rec = Rec()
    code, out, _ = run(out_event(message="merhaba dünya"), rec)
    assert code == 0 and out == b""
    assert rec.externals == [
        {
            "service": "svc-a",
            "target_label": "svc-b",
            "direction": "out",
            "at": NOW,
            "length": len("merhaba dünya".encode()),
            "sha256": sha("merhaba dünya"),
        }
    ]
    assert "merhaba" not in repr(rec.externals).replace(sha("merhaba dünya"), "")


@pytest.mark.parametrize(
    "tag",
    [
        '<cross-session-message from="svc-b" id="1">BODY</cross-session-message>',
        "<cross-session-message from='svc-b'>BODY</cross-session-message>",
        '<cross-session-message id="1" from = "svc-b" >BODY</cross-session-message>',
    ],
)
def test_in_parses_from_in_any_attribute_shape(tag: str) -> None:
    rec = Rec()
    code, out, _ = run(in_event(f"hello\n{tag}\nbye"), rec)
    assert code == 0 and out == b""
    assert len(rec.externals) == 1
    ext = rec.externals[0]
    assert ext["direction"] == "in" and ext["target_label"] == "svc-b"
    assert ext["service"] == "svc-a"
    assert ext["length"] == 4 and ext["sha256"] == sha("BODY")  # inside the tag only


def test_in_without_from_or_tag_skips() -> None:
    rec = Rec()
    run(in_event("<cross-session-message id='1'>x</cross-session-message>"), rec)
    run(in_event("just a prompt"), rec)
    run(in_event('<cross-session-message from="">x</cross-session-message>'), rec)
    assert rec.externals == []


def test_unresolvable_cwd_skips() -> None:
    rec = Rec()
    run(
        in_event(
            '<cross-session-message from="x">y</cross-session-message>', "D:/other"
        ),
        rec,
    )
    run({**out_event(), "cwd": "D:/other"}, rec)
    assert rec.externals == []


def test_malformed_stdin_returns_zero_silently() -> None:
    rec = Rec()
    for raw in (b"not json", b"\xff\xfe\x00", b"[]", b"{}", b""):
        code, out, _ = run(None, rec, raw=raw)
        assert code == 0 and out == b""
    assert rec.externals == []


def test_wrong_shapes_skip() -> None:
    rec = Rec()
    run({**out_event(), "tool_input": {"to": 5, "message": "x"}}, rec)
    run({**out_event(), "tool_input": {"to": "b", "message": 5}}, rec)
    run({**out_event(), "tool_name": "Bash"}, rec)
    assert rec.externals == []


def test_transport_down_returns_zero_with_class_name_only_on_stderr() -> None:
    rec = Rec(fail=HubUnavailable("secret body text"))
    code, out, err = run(out_event(message="secret body text"), rec)
    assert code == 0 and out == b""
    assert b"secret" not in err


def test_hanging_transport_times_out_within_budget() -> None:
    rec = Rec(block=True)
    import time

    t0 = time.monotonic()
    code, out, _ = run(out_event(), rec, timeout=0.3)
    assert code == 0 and out == b""
    assert time.monotonic() - t0 < 2.0
    assert rec.block is not None
    rec.block.set()


def test_missing_settings_exits_zero_silently() -> None:
    code, out, err = run(out_event(), None)
    assert code == 0 and out == b"" and err == b""


def test_default_factory_without_env_is_none() -> None:
    assert observe_hook.default_transport({}) is None


def test_script_runs_isolated_and_silent(tmp_path: Path) -> None:
    script = Path(observe_hook.__file__).resolve()
    proc = subprocess.run(
        [sys.executable, "-I", str(script)],
        input=json.dumps(out_event()).encode(),
        capture_output=True,
        timeout=20,
        cwd=tmp_path,
        env={"SYSTEMROOT": "C:/Windows", "PATH": ""},
    )
    assert proc.returncode == 0 and proc.stdout == b"" and proc.stderr == b""


def test_default_transport_builds_from_env_mapping() -> None:
    env = {
        "ORCHESTRA_NODE_NAME": "pc",
        "ORCHESTRA_NODE_HUB_URL": "http://127.0.0.1:8000",
        "ORCHESTRA_NODE_TOKEN": "t" * 40,
        "ORCHESTRA_NODE_WORKTREE_ROOT": "C:/wt",
        "ORCHESTRA_NODE_RUNTIME": "cli",
    }
    t = observe_hook.default_transport(env)
    assert t is not None
    t.close()
