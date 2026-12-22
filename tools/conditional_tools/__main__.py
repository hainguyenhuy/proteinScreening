"""Discover or run tools from the terminal."""

from .._cli import main
from . import ConditionalTools

if __name__ == "__main__":
    raise SystemExit(main(ConditionalTools))
