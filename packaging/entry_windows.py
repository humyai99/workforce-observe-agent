"""PyInstaller entry point for workforce-agent.exe (Windows build only)."""
import sys

from workforce_agent.cli import main

if __name__ == "__main__":
    sys.exit(main())