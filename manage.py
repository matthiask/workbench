#!/usr/bin/env python
import os
import sys

import speckenv


if __name__ == "__main__":  # pragma: no branch
    # WeasyPrint loads Pango from Homebrew on macOS. uv's hardened binary
    # drops DYLD_* variables, so set the path and restart Python itself.
    if (
        sys.platform == "darwin"
        and "DYLD_FALLBACK_LIBRARY_PATH" not in os.environ
        and os.path.isdir("/opt/homebrew/lib")
    ):  # pragma: no cover
        os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = "/opt/homebrew/lib"
        os.execv(sys.executable, [sys.executable, *sys.argv])

    BASE_DIR = os.path.dirname(__file__)

    speckenv.read_speckenv(
        filename=os.path.join(BASE_DIR, os.environ.get("DOTENV", ".env"))
    )
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workbench.settings")

    if sys.argv[1:2] == ["test"]:
        os.environ["NAMESPACE"] = "test"

    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)
