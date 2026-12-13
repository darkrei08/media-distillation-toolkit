#!/usr/bin/env python3
"""Back-compat wrapper: the adapter now lives in media_distill.asr_adapter."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from media_distill.asr_adapter import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
