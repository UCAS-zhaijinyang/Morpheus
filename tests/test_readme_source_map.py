import re
from pathlib import Path


def test_readme_links_to_every_python_source():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"\]\((src/[^)]+\.py)\)", readme))
    actual = {path.relative_to(root).as_posix() for path in (root / "src").rglob("*.py")}
    assert documented == actual
