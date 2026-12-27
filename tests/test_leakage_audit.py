"""The audit's measures separate a tool that states a function from one that reports data."""

import random

from tools.leakage_audit import rates, reference_words, words


def test_words_skip_identifier_fields_and_generic_terms():
    found = {
        w
        for _, w in words(
            {"source": "https://x/glycolysis", "label": "glycolysis pathway", "n": 3}
        )
    }
    assert found == {"glycolysis", "pathway"}, (
        "A record's source URL and plain numbers say nothing"
    )
    assert not {w for _, w in words(["The protein complex binding region"])}


def test_function_and_localization_words_are_kept_apart():
    feedback = {
        "functions": [
            {
                "description": "Phosphoglycerate kinase, enzyme",
                "localization": "mitochondrion",
                "functional_sites": None,
                "comments": None,
            }
        ]
    }
    function, place = reference_words(feedback)
    assert "phosphoglycerate" in function and "mitochondrion" not in function
    assert place == {"mitochondrion"}


def test_a_tool_that_restates_the_function_shows_an_excess_and_a_measurement_does_not():
    references = [{f"word{i}", f"term{i}"} for i in range(8)]
    rows = [(i, None) for i in range(8)]
    leaking = {i: set(references[i]) for i in range(8)}
    neutral = {i: {"hek293t"} for i in range(8)}
    hit, shuffled, excess = rates(rows, leaking, references, 30, random.Random(0))
    assert hit == 1.0 and shuffled < 0.3 and excess > 0.7
    assert rates(rows, neutral, references, 30, random.Random(0)) == (0.0, 0.0, 0.0)
