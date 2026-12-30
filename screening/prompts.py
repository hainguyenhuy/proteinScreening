"""Standalone system messages taken verbatim from prompt_sample.md."""

from pathlib import Path

DIRECTORY = Path(__file__).with_name("agent_prompts")
ROLES = ("explorer", "executor", "agent", "bio", "chair", "reflector")
PROMPTS = {
    name: (DIRECTORY / f"{name}.md").read_text(encoding="utf-8").removesuffix("\n")
    for name in ROLES
}

RSI_PROMPTS = {
    role: (DIRECTORY / f"{role}.md").read_text(encoding="utf-8").strip()
    for role in ("constructor", "bio_rsi", "graph_rsi", "chair_rsi", "reflector_rsi")
}
ALL_PROMPTS = {**PROMPTS, **RSI_PROMPTS}
