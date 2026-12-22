#!/usr/bin/env python
"""
Run the package's tests without a host project.

    python runtests.py                       # all tests
    python runtests.py -v 0                  # quiet
    python runtests.py tests.test_django     # one module
"""

import os
import sys


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.settings")
    from django.core.management import execute_from_command_line

    args = sys.argv[1:]
    # Without a label, run all the tests.
    if not any(arg.startswith("tests") for arg in args):
        args.insert(0, "tests")
    execute_from_command_line([sys.argv[0], "test", *args])


if __name__ == "__main__":
    main()
