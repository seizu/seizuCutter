"""Application entry point."""

import argparse
import sys

from seizucutter import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seizucutter", description="SeizuCutter")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="use the simulator instead of a real printer",
    )
    args = parser.parse_args(argv)
    # Import only here: --version and --help need no window.
    from seizucutter.ui import app

    app.run(simulate=args.simulate)
    return 0


if __name__ == "__main__":
    sys.exit(main())
