"""Run the project's current or full test selection."""

import argparse
import sys
from pathlib import Path
from unittest import TestLoader, TestSuite, TextTestRunner


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("group", choices=("current", "full"))
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent / "tests"
    files = ([root / "test_project.py", root / "test_scheduling.py"]
             if args.group == "current" else sorted(root.glob("test_*.py")))
    if args.list:
        for path in files:
            print(path.relative_to(root))
        return 0
    loader = TestLoader()
    suite = TestSuite(loader.discover(str(path.parent), pattern=path.name) for path in files)
    return 0 if TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
