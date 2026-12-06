"""Print the registered baselines from baselines.yaml (make list)."""

from __future__ import annotations

from pathlib import Path
import sys

import yaml


def main() -> int:
    base = Path(__file__).resolve().parent
    path = base / "baselines.yaml"
    if not path.is_file():
        print(f"missing config: {path}", file=sys.stderr)
        return 1
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for name, spec in (data.get("baselines") or {}).items():
        cases = [c.get("id") for c in spec.get("cases") or []]
        print(f"{name:8} root={spec.get('root')} mode={spec.get('mode')} cases={cases}")
    print("default:", data.get("default"), "auto:", data.get("auto"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
