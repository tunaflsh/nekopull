"""Entry point for ``python -m nekopull`` and PyInstaller bundles."""

from __future__ import annotations

from nekopull.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
