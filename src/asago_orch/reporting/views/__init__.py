"""Views both reports share: pieces of a page built from the backbone.

A view takes the backbone (and, for a developer, the results) and returns kit
markup. Views read values only; none opens a file.
"""

from asago_orch.reporting.views.backbone import backbone_map, harm_cards

__all__ = ["backbone_map", "harm_cards"]
