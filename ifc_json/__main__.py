# SPDX-License-Identifier: Apache-2.0
"""Module entrypoint for `python -m ifc_json`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
