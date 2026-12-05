"""PyInstaller entry point for WorkforceAgent.exe — windowed employee app."""
import sys

from workforce_agent.cli import main

if __name__ == "__main__":
    sys.exit(main(["app", *sys.argv[1:]]))
