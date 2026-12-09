"""Module entrypoint for `python -m tokflame`."""

import sys

from tokflame.cli import main

if __name__ == "__main__":
    sys.exit(main())
