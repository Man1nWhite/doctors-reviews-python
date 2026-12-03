"""Catch drift between documented configuration and runtime settings."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [ROOT / "main.py", ROOT / "sentiment_service.py", ROOT / "collect_reviews.py",
           ROOT / "docker/entrypoint.py", *ROOT.glob("app/*.py"), *ROOT.glob("collectors/*.py")]


def test_literal_getenv_keys_are_documented():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    keys = set()
    for source in SOURCES:
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"
                    and node.func.attr == "getenv" and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                keys.add(node.args[0].value)
    assert keys
    assert not {key for key in keys if f"`{key}`" not in readme}


def test_example_variables_are_used_and_documented():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    code = "\n".join(path.read_text(encoding="utf-8") for path in SOURCES)
    code += (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    keys = re.findall(r"(?m)^([A-Z][A-Z0-9_]*)=", example)
    assert keys
    assert not {key for key in keys if key not in code}
    assert not {key for key in keys if f"`{key}`" not in readme}
