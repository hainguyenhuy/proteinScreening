"""Discover or run tools from the terminal."""

from .._cli import main
from . import InteractionalTools

if __name__ == "__main__":
    raise SystemExit(main(InteractionalTools))
