"""Compatibility entry point for scripts written before the Fencelet rename."""

from fencelet import main


if __name__ == "__main__":
    raise SystemExit(main())
