"""Console entry point used by the PyInstaller command-line build."""

from __future__ import annotations

import multiprocessing


def main() -> int:
    multiprocessing.freeze_support()
    from ncm_studio.cli import main as cli_main

    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())
