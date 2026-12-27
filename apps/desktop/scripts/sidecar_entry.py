"""PyInstaller entry point for the CCWerner sidecar executable."""

from ccwerner.sidecar.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
