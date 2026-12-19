"""Module entrypoint for `python -m harness`."""

import importlib

main = importlib.import_module("harness.cli").main
raise SystemExit(main())
