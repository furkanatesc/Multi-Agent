import ast
import pathlib
import sys

CORE = pathlib.Path("src/orchestra/core")


def test_core_imports_only_stdlib_and_itself() -> None:
    allowed_prefixes = ("src.orchestra.core",)
    stdlib = set(sys.stdlib_module_names)
    for f in CORE.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for n in names:
                assert n.split(".")[0] in stdlib or n.startswith(allowed_prefixes), (
                    f"{f}: {n}"
                )
