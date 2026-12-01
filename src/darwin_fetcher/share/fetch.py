"""Thin script entry point (runnable from the repository or the wheel)."""

import sys

from darwin_fetcher.cli import main

if __name__ == "__main__":
    sys.exit(main())
