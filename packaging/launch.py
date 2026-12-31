"""Entry script for packaged builds; ``auto_clicker/__main__.py`` only works as a module."""

import sys

from auto_clicker.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
