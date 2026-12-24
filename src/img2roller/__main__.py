"""``python -m img2roller`` entry point."""
from __future__ import annotations

import sys

from img2roller.cli import main

if __name__ == "__main__":
    sys.exit(main())
