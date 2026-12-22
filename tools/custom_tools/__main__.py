"""List, inspect or call enabled custom tools."""

from .._cli import main
from . import CustomTools

if __name__ == "__main__":
    raise SystemExit(main(CustomTools))
