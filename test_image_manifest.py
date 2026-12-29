"""Guard explicit Dockerfile and .dockerignore Python runtime inventory."""
import ast
from pathlib import Path
import re


def test_docker_runtime_imports_are_included():
    root = Path(__file__).parent
    manifest = (root / "Dockerfile").read_text()
    allowed = set((root / ".dockerignore").read_text().splitlines())
    copied = set(re.findall(r"\b[\w]+\.py\b", manifest))
    local = {path.name for path in root.glob("*.py")}
    assert "app.py" in copied and "dashboard_history.py" in copied
    for name in copied:
        assert "!" + name in allowed, name
        for node in ast.walk(ast.parse((root / name).read_text())):
            if isinstance(node, ast.Import):
                modules = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module.split(".")[0]]
            else:
                continue
            for module in modules:
                if module + ".py" in local:
                    assert module + ".py" in copied, (name, module)
