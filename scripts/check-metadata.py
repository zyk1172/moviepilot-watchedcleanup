"""Validate independent marketplace entries without rewriting the retained V2 payload."""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    for generation in ("v2", "v3"):
        meta = json.loads((ROOT / f"package.{generation}.json").read_text())["WatchedCleanup"]
        source = ROOT / f"plugins.{generation}" / "watchedcleanup" / "__init__.py"
        tree = ast.parse(source.read_text())
        versions = [
            ast.literal_eval(node.value)
            for cls in tree.body
            if isinstance(cls, ast.ClassDef) and cls.name == "WatchedCleanup"
            for node in cls.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "plugin_version" for target in node.targets)
        ]
        if versions != [meta["version"]] or next(iter(meta["history"]), None) != "v" + meta["version"]:
            raise SystemExit(f"{generation} marketplace version/history mismatch")


if __name__ == "__main__":
    main()
