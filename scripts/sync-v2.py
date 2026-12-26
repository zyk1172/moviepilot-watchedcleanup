"""Keep the V2 marketplace payload in sync with the shared plugin sources."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    latest = ROOT / "plugins.v3" / "watchedcleanup"
    legacy = ROOT / "plugins.v2" / "watchedcleanup"
    metadata = json.loads((ROOT / "package.v3.json").read_text())
    metadata["WatchedCleanup"]["system_version"] = ">=2.14.6,<3"
    # The official V2 index has no plugin_readme field; keep it V3-only.
    metadata["WatchedCleanup"].pop("plugin_readme", None)
    payload = {legacy / path.name: path.read_bytes() for path in latest.glob("*.py")}
    payload[ROOT / "package.v2.json"] = (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode()
    for path, data in payload.items():
        if args.check:
            if not path.is_file() or path.read_bytes() != data:
                parser.error(f"{path.relative_to(ROOT)} is out of sync. Run python scripts/sync-v2.py")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    extras = set(legacy.glob("*.py")) - set(payload)
    if extras:
        parser.error(f"Remove stale V2 modules: {', '.join(path.name for path in sorted(extras))}")


if __name__ == "__main__":
    main()
