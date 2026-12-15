"""Validate the release tag and print its changelog section."""

import json
import re
import sys
import tomllib
from pathlib import Path

tag = sys.argv[1]
if not re.fullmatch(r"v(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", tag):
    sys.exit("Expected vX.Y.Z")
backend = Path("services/backend")
versions = {
    path: json.loads(Path(path).read_text())["version"]
    for path in ("package.json", "apps/web/package.json")
}
versions["backend"] = tomllib.loads((backend / "pyproject.toml").read_text())["project"]["version"]
packages = tomllib.loads((backend / "uv.lock").read_text())["package"]
versions["uv.lock"] = next(p["version"] for p in packages if p["name"] == "smell-backend")
api = (backend / "src/smell/main.py").read_text()
versions["FastAPI"] = re.search(r'^    version="([^"]+)",', api, re.M)[1]
for name, version in versions.items():
    if version != tag[1:]:
        sys.exit(f"{name} has version {version}, expected {tag[1:]}")
sections = Path("CHANGELOG.md").read_text().split("\n## ")
notes = [s.partition("\n")[2].strip() for s in sections[1:] if s.partition("\n")[0] == tag]
if len(notes) != 1 or not notes[0]:
    sys.exit(f"Expected one non-empty changelog entry for {tag}")
print(notes[0])
