"""`python -m omnirank` runs the CLI (used by `omnirank mcp` client configs)."""
import sys

from .cli import main

sys.exit(main())
