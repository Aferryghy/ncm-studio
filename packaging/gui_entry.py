"""Windowed entry point used by the PyInstaller desktop build."""

from __future__ import annotations

import multiprocessing
import sys


def main() -> int:
    multiprocessing.freeze_support()
    from ncm_studio.gui import launch_gui

    return launch_gui(list(sys.argv[1:]) or None)


if __name__ == "__main__":
    raise SystemExit(main())
