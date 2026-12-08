"""Fail-fast preflight for the fused NexusFlow runtime."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.config import load_config  # noqa: E402
from libs.nexusflow import NexusFlowClient  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="configs/default.yaml")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    if not cfg.nexusflow.enabled:
        print(json.dumps({
            "enabled": False,
            "ready": False,
            "message": "NexusFlow fusion mode is disabled",
        }, ensure_ascii=False, indent=2))
        return 0
    report = NexusFlowClient(cfg.nexusflow).health()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ready") else 1


if __name__ == "__main__":
    raise SystemExit(main())
