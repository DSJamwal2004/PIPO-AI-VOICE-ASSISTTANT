"""PyInstaller entry point: `PIPO.exe` = `python -m pipo serve --app` (any CLI arguments are passed through)."""

import sys

from pipo.__main__ import main

if __name__ == "__main__":
    argv = sys.argv[1:] or ["serve", "--app"]
    sys.exit(main(argv))
