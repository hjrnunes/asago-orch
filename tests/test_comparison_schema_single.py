"""Comparison validation accepts only the current schema and consistent counts."""

from asago_orch.run.comparison import compare, valid_comparison


def test_only_the_current_comparison_schema_is_accepted() -> None:
    document = compare(())
    assert valid_comparison(document)
    assert not valid_comparison({**document, "schema": "tool-comparison-v0"})
    assert not valid_comparison({**document, "counts": {}})
    assert not valid_comparison(None)
