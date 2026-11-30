"""阶段 0.5 撤销试验入口。"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from spikes.undo_trial import ROOT, run_all

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段 0.5 撤销、重做和快照回退试验")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "phase05" / "visual")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    result = run_all(args.out)
    logger.info("%s", result["summary"]["conclusion"])
    logger.info("报告：%s", args.out / "index.html")
    return 0 if result["summary"]["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
