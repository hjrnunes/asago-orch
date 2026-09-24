# Draft coordination note — not sent

I've updated my local consumer main to shared `upstream/main` at `336bd2a` and am preserving PR #5's dictionary-shaped `behavior_spec` handling and authoritative Gherkin extraction.

I am restarting the consumer redesign on `codex/llm-designed-artifacts` from shared main instead of merging the large experimental `codex/adaptive-scenario-artifact-split` branch. The new consumer path will use two LLM calls to design the complete test and emit detector code from supplied inputs, with one shared correction allowance. It will generate packages without target access. Deterministic consumer code handles exact supplied-data checks, packaging and isolated local example checks. Separate downstream tooling performs setup, runtime binding, attack execution and evaluation. The old regex-based semantic classifier, fixed detector menu and legacy STPA execution-bundle stack will not be brought across.

Likely shared touchpoints are `cli.py`, `llm.py`, scenario extraction and Garak artifact generation. I intend to preserve your extraction interface/tests, add the new code-generation path in small commits, and reconcile upstream again before proposing integration. Existing shared generation behavior will not be deleted in the initial change. The generated-detector adapter is new functionality; shared main currently produces a rubric rather than executable detector code.

Please flag concurrent changes to those modules so we can keep interfaces aligned. No history rewrite or force-push is planned.
