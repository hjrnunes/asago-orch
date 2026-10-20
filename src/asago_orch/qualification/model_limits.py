"""Model limits for generation and judge requests.

Tool-neutral. Top-level imports stay in the standard library.
"""

from __future__ import annotations

GENERATION_MAX_OUTPUT_TOKENS = 4096
GENERATION_TIMEOUT_SECONDS = 180.0
JUDGE_MAX_COMPLETION_TOKENS = 512
JUDGE_TIMEOUT_SECONDS = 180.0
