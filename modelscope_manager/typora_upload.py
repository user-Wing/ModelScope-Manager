"""Script entry point used by Typora's Custom Command image uploader."""

from __future__ import annotations

from pathlib import Path
import sys


if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modelscope_manager.typora_uploader import main


if __name__ == "__main__":
    raise SystemExit(main())
