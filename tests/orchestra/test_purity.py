import ast
import pathlib
import sys

CORE = pathlib.Path(__file__).resolve().parents[2] / "src" / "orchestra" / "core"
ALLOWED_MODULE = "src.orchestra.core"


def test_core_imports_only_stdlib_and_itself() -> None:
    stdlib = set(sys.stdlib_module_names)
    files = list(CORE.rglob("*.py"))
    assert files, f"no core files found under {CORE}"
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level <= 1, f"{f}: relative import escapes core"
                if node.level == 1 or not node.module:
                    continue
                names = [node.module]
            else:
                continue
            for n in names:
                ok = (
                    n.split(".")[0] in stdlib
                    or n == ALLOWED_MODULE
                    or n.startswith(ALLOWED_MODULE + ".")
                )
                assert ok, f"{f}: {n}"
