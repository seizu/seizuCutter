"""Start script for PyInstaller, calls the entry point of the application."""
import sys

from seizucutter.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
