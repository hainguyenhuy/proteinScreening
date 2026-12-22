"""List, inspect or call tools across all toolkits."""

from ._cli import main
from .catalog import AllTools

if __name__ == "__main__":
    raise SystemExit(main(AllTools))
