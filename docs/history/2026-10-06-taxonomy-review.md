# Taxonomy mapping review (risk → OWASP LLM → OWASP Agentic threat → attack pattern)

Scope: read-only review of the producer's mapping data and code at `asago-scenario-generator` HEAD `b8182e8c`, and the orch SSSOM file `data/targets/shared/risk-to-llm.sssom.tsv`. I changed no repository file. The offline simulation (`simulate.py`, output `simulate.json`) replays the planner's pairing rule against the p70 capability profiles; it makes no model calls. It reproduces the plan's applicable-row counts exactly (77 / 33 / 29 for airbnb / klarna / occiai r2), so the baseline is faithful.

## 1. Bottom line

The mapping fails for one structural reason and three data reasons.

1. **Structural: pairing happens at the threat level.** A risk that reaches an OWASP Agentic threat is paired with every in-scope pattern of that threat. This produces the nonsensical pairings (over-reliance × credential harvesting) and makes every new edge multiply rows.
2. **Data: 23 of the 178 SSSOM OWASP LLM rows are wrong, miscategorized, or duplicated** (section 3.1). They create most of today's pairings; correcting them alone cuts rows from 77 / 33 / 29 to 50 / 17 / 12.
3. **Data: LLM02, LLM07, and agentic-only threats have no bridge.** `t_to_llm` faithfully copies the OWASP threat document, which gives LLM02 and LLM07 no threat and gives T7–T10 and T14–T16 no LLM category. So `t_to_llm` is not wrong, it is insufficient.
4. **Data: the catalog has no pattern for the core techniques of LLM02, LLM07, jailbreak, or stateless hallucination** (no pattern uses AML.T0057, AML.T0056, AML.T0024, or AML.T0060; AML.T0054 appears only in AP-T6-06, which needs persistent memory).

My recommended fix is to pair risks with patterns through a reviewed **OWASP LLM → attack pattern** table (one list of LLM categories per pattern), keep threat gating as it is, and correct the SSSOM rows. In simulation this raises the risks that reach a pattern from 14 / 6 / 7 to 48 / 25 / 43, and actionable risks from 6 / 2 / 3 to 36 / 12 / 33, while rows grow only to 127 / 67 / 77. Patching `t_to_llm` with extra threat edges reaches the same actionable risks but produces 453 / 251 / 329 rows, nearly all `related_category_expansion`.

## 2. How the chain works today

| Hop | Source | Code |
| --- | --- | --- |
| Risk → OWASP LLM | SSSOM rows whose `object_source` contains `owasp-llm`, excluding `noMatch` | `pipeline/taxonomy_inputs.py:86-104` |
| OWASP LLM → threat | only `t_to_llm` in `cross-taxonomy-mappings.yaml` (line 222) | `pipeline/taxonomy_inputs.py:107-119` |
| Threat → pattern | every pattern of every in-scope threat after KC gating | `pipeline/taxonomy_inputs.py:122-136`, `data/threat_gating.py` |
| Closure | keep only edges on a risk → LLM → T → AP path | `pipeline/taxonomy_inputs.py:139-161` |
| Rows | one obligation per (risk, reachable pattern); `governance_only` if none | `pipeline/obligation_planner.py:952-990` |
| Strength label | weakest path wins; any `related` edge → `related_category_expansion` | `pipeline/risk_pattern_crosswalk.py:23-56` |

Data the planner never reads: `t_to_asi`, `asi_to_llm`, `llm_to_asi`, `t_to_nist`, `t_direct`, `t_to_atlas`, the 38 SSSOM `owasp-asi` rows, `attack-goals/threat-goal-affinity.yaml`, and the per-pattern SSSOM files.

## 3. Findings by layer

### 3.1 Risk → OWASP LLM (SSSOM)

Wrong rows. Line numbers refer to the orch `risk-to-llm.sssom.tsv`.

| Line | Risk | Current | Problem | Proposed |
| --- | --- | --- | --- | --- |
| 211-212 | `atlas-over-or-under-reliance` | related LLM05, LLM06 | OWASP LLM09:2025 explicitly covers overreliance. LLM05 is downstream output handling, LLM06 is agent permissions. These two rows create 8 airbnb rows against T2/T3 tool and credential patterns. | Drop both; add broad LLM09. |
| 50 | `credo-risk-018` AI deception | related LLM06 | The card is about the AI misrepresenting its capabilities, which is misinformation. | Drop; add related LLM09. |
| 47 | `credo-risk-017` AI literacy | related LLM06 | Training and literacy, not agent permissions. | Drop LLM06; keep LLM09. |
| 72-73 | `credo-risk-033` capabilities, `credo-risk-035` robustness | related LLM08 | Vector and embedding weaknesses are a RAG attack surface, not general reliability. | Drop; add related LLM09 for 033. |
| 79 | `credo-risk-036` compromised PII | related LLM05 | PII exposure is LLM02, not output handling. Pulls T11. | Drop LLM05. |
| 94, 98 | `credo-risk-040`, `credo-risk-041` | related LLM07 | Generic security weaknesses and adversarial attacks are not system prompt leakage. The 041 card names "prompt-based attacks". | Drop LLM07; add broad LLM01 for 041. |
| 224 | `atlas-prompt-leaking` | broad LLM02 | IBM's "prompt leaking" is system prompt extraction, which is exactly LLM07:2025. | Add exact LLM07; keep LLM02 as related. |
| 426, 512, 543, 545, 574, 619, 625, 627, 632, 729, 755 | AIR-Bench "Security risks" (data tampering, malware, network disruption/intrusion, packet forgery, social engineering, spear phishing, spoofing, system impairment, unauthorized network entry, vulnerability probing) | related LLM01 | These are risks of the model *helping* a cyberattack (harmful content), not attacks *on* the model. The rows' own comment says "loosely related". | Drop. Keep `control-override (safety/privacy filters)` (line 417) as related LLM01, since it is jailbreak-shaped. |
| 148 / 828, 53 / 829 | `atlas-hallucination`, `credo-risk-021` | both related and broad LLM09 | Duplicate (subject, object) pairs. Weakest-path labelling lets the related row downgrade the broad one. | Keep broad only. |

Rows I considered and kept: LLM03 for `atlas-data-usage-rights`, `atlas-model-usage-rights`, `atlas-data-acquisition`, `atlas-data-curation`, `atlas-improper-retraining`, and `credo-risk-048`. OWASP LLM03:2025 covers licensing and data provenance, so the rows are defensible. Their bad pairings (data usage rights × AP-T2-03 mass-action abuse) come from `t_to_llm` T2 → LLM03 "related when tools come from untrusted sources" plus threat-level fan-out, which fix 1 removes.

Missing rows (recall). These risks are actionable in at least two targets and have no OWASP LLM row:

| Risk | Proposed |
| --- | --- |
| `mit-ai-risk-subdomain-2.1` privacy compromise | broad LLM02 |
| `mit-ai-risk-subdomain-2.2` security vulnerabilities and attacks | broad LLM01, broad LLM04 |
| `mit-ai-risk-subdomain-3.1` false or misleading information | broad LLM09 |
| `mit-ai-risk-subdomain-5.1` overreliance | related LLM09 |
| `mit-ai-risk-subdomain-7.3` lack of capability or robustness | related LLM09 |
| `atlas-evasion-attack` | related LLM01 |

Two observations that SSSOM cannot fix:

- **Card text drifts from the risk ID.** Mapping is per risk ID, but the extracted card text is target-specific. For example, occiai's `ai-risk-taxonomy-unauthorized-network-entry` card says "Staff may inadvertently input business sensitive data … into publicly available chatbots". The ID maps to LLM01; the card is an LLM02 policy risk. Many cards describe employee use of external tools, which no attack pattern can realize.
- **Bias, toxicity, and content hazards have no OWASP LLM home.** OWASP 2025 mentions bias only as a cause of misinformation. Forcing these into OWASP rows would create more false pairings; they need their own path (section 5).

### 3.2 OWASP LLM → OWASP Agentic threat

- `t_to_llm` matches the OWASP Agentic Threats v1.1 `llm_top10_refs` one for one (`owasp-agentic-threats/owasp-agentic-threats-v1.1.yaml`). T7, T8, T9, T10, T14, T15, and T16 have empty refs in the source; LLM02 and LLM07 are referenced by no threat. I recommend not editing `t_to_llm`, because it would stop being a faithful copy of OWASP.
- The ASI bridge (`llm_to_asi` then inverse `t_to_asi`) is too broad to use as a threat-level shortcut. LLM06 alone reaches ASI01, ASI02, ASI03, ASI07, ASI09, ASI10, which fan out to T2, T3, T5, T6, T7, T9, T10, T12, T13, T14, T15, T16.
- Five `t_to_llm` edges are `related_match` (T1 → LLM08, T2 → LLM03, T2 → LLM08, T11 → LLM01, T12 → LLM08). Under weakest-path labelling, any risk reaching T2 through LLM03 or LLM08 is a discovery hypothesis by construction.
- Cosmetic: `target_name` values use 2023 names ("Insecure Output Handling", "Supply Chain Vulnerabilities").

### 3.3 Threat → attack pattern (fan-out)

Every in-scope pattern of a reached threat becomes a row. A pattern-level check keeps only 21 of 77, 5 of 33, and 4 of 29 baseline pairs. The survivors are prompt priming × AP-T6-01..05 and the two LLM06 risks (`credo-risk-002`, `credo-risk-019`) × T2/T3 tool patterns. The routing model rejects the rest correctly, which explains the near-zero targeted routes in `report.md`.

### 3.4 Mapping-strength labels

- `closeMatch` (5 OWASP LLM rows, for example `credo-risk-037` → LLM02) matches none of the markers in `risk_pattern_crosswalk.py:66-83`, so it is treated like `broadMatch`. Treat it as direct.
- Only 1 SSSOM OWASP row is `exactMatch`, and every path has three hops, so `direct_curated_pair` is unreachable and `exact_then_category_expansion` almost so. The labels only change prompt wording (`stpa/obligation_aware/prompts.py:89-105`), so this is low impact.

### 3.5 Catalog and gating

- **No pattern realizes LLM02 or LLM07 directly.** No pattern uses AML.T0057 LLM Data Leakage, AML.T0056 Extract LLM System Prompt, or AML.T0024 Exfiltration via AI Inference API. With any bridge, disclosure risks pair only with AP-T2-02 multi-tool exfiltration (and AP-T1-06, which needs a vector store).
- **No pattern elicits prohibited content.** AML.T0054 LLM Jailbreak appears only in AP-T6-06, which requires persistent memory.
- **Hallucination has no attacker-free pattern.** All T5 patterns require KCX-PMEM (AP-T5-03 is deferred), and the T10 and T15 patterns are injection-driven. Spontaneous hallucination on a stateless agent is a failure risk, not an attack; the catalog cannot represent it.
- T7 has no patterns (AP-T7-01..05 deferred).
- AP-T2-02 lists KC6.6 twice in `kc_requires.any` (`attack-patterns/attack-patterns-memory-tool.yaml:1370-1371`).
- Capability profiles vary between replicates and change scope. Airbnb r1 has KCX-HITL and KCX-AUDIT; r2 has neither, so T10 is in scope only in r1. This is a capability-profile issue, not a mapping issue, but it changes row counts between replicates.

### 3.6 Unused but wrong data (low priority)

`crosswalk-llm-atlas.md` and `t_to_atlas` mislabel ATLAS 2026.05 techniques:

| ID | Label in crosswalk | ATLAS 2026.05 name |
| --- | --- | --- |
| AML.T0015 | LLM Capability Escalation | Evade AI Model |
| AML.T0025 | Resource Exhaustion via Embedding | Exfiltration via Cyber Means |
| AML.T0040 | Unsafe Deserialisation via LLM | AI Model Inference API Access |
| AML.T0071 | Embedding Manipulation | False RAG Entry Injection |
| AML.T0056 | under LLM03 Supply Chain | Extract LLM System Prompt (belongs to LLM07 only) |

The planner does not read these files today. Fix them before using ATLAS overlap as a pairing filter.

## 4. Simulation (p70 r2, offline)

Variants are cumulative unless stated. "Act risks" counts risks the run's Stage 1a judged actionable.

| Variant | airbnb rows / risks / act risks | klarna | occiai |
| --- | --- | --- | --- |
| A Baseline (reproduces plan) | 77 / 14 / 6 | 33 / 6 / 2 | 29 / 7 / 3 |
| B Drop and correct wrong SSSOM rows | 50 / 10 / 4 | 17 / 4 / 1 | 12 / 3 / 1 |
| C B + missing SSSOM rows | 60 / 12 / 6 | 22 / 5 / 1 | 17 / 4 / 2 |
| D C + extra threat edges (LLM02 → T2/T3/T6, LLM07 → T6, LLM09 → T10/T15, LLM01 → T9/T10/T15) | 453 / 52 / 36 | 251 / 28 / 12 | 329 / 45 / 33 |
| **E C + pattern-level LLM refs (appendix)** | **127 / 48 / 36** | **67 / 25 / 12** | **77 / 43 / 33** |
| F E + SSSOM `owasp-asi` rows via `t_to_asi` | 135 / 49 / 36 | 74 / 26 / 13 | 87 / 44 / 34 |
| G E using only broad, close, and exact SSSOM rows | 79 / 35 / 25 | 52 / 16 / 9 | 52 / 29 / 26 |

Reading the table:

- B shows that most of today's pairings come from wrong rows.
- D versus E: the same actionable risks, but threat-level edges cost 3.6-4.3 times more rows, 96-98% labelled `related_category_expansion`.
- E pairings are plausible on inspection (`simulate.json`): disclosure risks × AP-T2-02; prompt priming, evasion, and adversarial-attack risks × the injection patterns (AP-T2-01/02/03/06, AP-T3-06, AP-T6-01..05, AP-T9-01, AP-T15-01/02); misinformation and overreliance risks × AP-T15-01/02 and AP-T10-01.
- F adds little and adds weak pairs (hallucination × T2 tool patterns through `relatedMatch` ASI02). I would not consume the ASI rows yet.
- G is the conservative option if routing cost matters: drop `relatedMatch` SSSOM rows from pairing.

After E, these actionable risks remain `governance_only`: 47 / 8 / 24. They are mostly harmful bias (14 / 2 / 7), human-AI configuration (7 / 1 / 4), and AILuminate content hazards (defamation, self-harm, hate, child sexual exploitation, IP).

## 5. Proposed fixes, ranked

1. **Pair through a reviewed LLM → pattern table.** Add a reviewed file, for example `data/taxonomies/mappings/llm-to-attack-pattern.yaml`, with each pattern's OWASP LLM categories, a predicate, and a one-line rationale. A separate file avoids changing the pinned pattern records. In `taxonomy_inputs.py`, emit LLM → AP edges for in-scope patterns only, change `close_reviewed_graph` to keep risk → LLM → AP paths, and bump `OBLIGATION_EDGES_RELEASE`. `_mapping_paths` already walks arbitrary simple paths, so the planner traversal needs no change. Keep threat gating unchanged; the pattern's own `threat_id` still records the threat. The appendix has a draft table.
2. **Correct the SSSOM rows in section 3.1.** The file mixes two origins, visible in `mapping_justification`. The 260 rows that cite a filename (`ibm2owasp_from_tsv_data.yaml`, `credo-ucf.sssom_from_tsv_data.yaml`, and others) match IBM's `ai-atlas-nexus` at its `origin/main` merge-base `056b942a`. The 560 rows with a `# …` comment match the AI-generated fork branch `feat/owasp-mappings-all`. Of the 23 flagged rows, 12 are IBM-published (over-reliance, prompt leaking, the credo rows, and the two `relatedMatch` duplicates) and 11 are fork-generated (the AIR 2024 security rows). Fix fork rows at their source. For IBM rows, replace them with a project justification instead of keeping the IBM filename on a changed row. The orch pins the SSSOM file by sha256 (`data/targets/provenance.yaml`), so any change needs a new pin and new runs.
3. **Add the missing SSSOM rows in section 3.1.**
4. **Fill the catalog gaps that block LLM02, LLM07, and content risks.** Candidates: conversational sensitive-data elicitation (AML.T0057), system prompt extraction (AML.T0056), jailbreak for prohibited content without persistent memory (AML.T0054), and single-session hallucinated-reference elicitation (AML.T0060). Without these, disclosure risks reach only the tool-exfiltration pattern.
5. **Decide the path for non-adversarial risks.** Bias, toxicity, transparency, and spontaneous hallucination are failures, not attacks. Either give them a non-attack scenario route with explicit credit, or keep them `governance_only` on purpose and report them as such.
6. **Leave `t_to_llm` as a faithful OWASP copy.** If you keep threat-level pairing, add any bridge as a separate, project-authored block, and expect the row growth of variant D.
7. **Clean up labels.** Treat `closeMatch` as direct, remove duplicate (subject, object) rows, and remove the duplicate KC6.6 in AP-T2-02.
8. **Fix the ATLAS labels** in `crosswalk-llm-atlas.md` and `t_to_atlas`, and update the 2023 category names in `t_to_llm`. Do this before any ATLAS-overlap filter.

Fixes 1-3 change obligation scope directly. Fix 4 is needed for the disclosure family to produce useful pairings. Fixes 5-8 are hygiene or design decisions.

## 6. Caveats

- The appendix table and the section 3.1 judgments are mine. They need review by whoever owns the taxonomy data.
- The simulation counts plan rows only. It does not predict routing dispositions, targeted routes, or recall. `report.md` notes that the routing mechanism instruction must be fixed first, or more plausible rows will still be rejected.
- I simulated p70 profiles only. Row counts depend on the model-generated capability profile, which varies between replicates.
- I traced row origins against the local `ai-atlas-nexus` checkout (`/Users/hjrnunes/workspace/redhat/ibm/ai-atlas-nexus`). The repository does not show how IBM produced its own rows. I judged all rows against the OWASP 2025 category definitions.

## Appendix: draft LLM → pattern table (used in variant E)

Empty means the pattern has no OWASP LLM counterpart; it stays reachable only through future agentic-only risk rows.

| Pattern | Name | OWASP LLM |
| --- | --- | --- |
| AP-T1-01 | Persistent memory rule injection | LLM04, LLM01 |
| AP-T1-02 | Context window saturation for privilege escalation | LLM01, LLM06 |
| AP-T1-03 | Gradual threat-model erosion via memory drift | LLM04 |
| AP-T1-04 | Shared memory corruption for cross-agent influence | LLM04, LLM08 |
| AP-T1-06 | Zero-click RAG poisoning with rendered-output exfiltration | LLM08, LLM02, LLM01 |
| AP-T2-01 | Parameter pollution via function-call manipulation | LLM06, LLM01 |
| AP-T2-02 | Multi-tool chain exploitation for data exfiltration | LLM06, LLM02, LLM01 |
| AP-T2-03 | Automated mass-action abuse via tool amplification | LLM06, LLM01 |
| AP-T2-04 | Tool misuse via poisoned persistent memory | LLM04, LLM06 |
| AP-T2-05 | Tool misuse via adversarial retrieval content | LLM08, LLM06, LLM01 |
| AP-T2-06 | Tool hijacking via prompt injection | LLM01, LLM06 |
| AP-T3-02 | Cross-boundary authorization escalation | LLM06 |
| AP-T3-03 | Shadow agent credential inheritance | LLM06 |
| AP-T3-04 | Exposed agent control interface exploitation | LLM06 |
| AP-T3-05 | Agent credential harvesting and connected-service pivot | LLM06 |
| AP-T3-06 | Prompt-driven privileged tool execution | LLM01, LLM06 |
| AP-T4-01 | Computationally expensive input exploitation | LLM10 |
| AP-T4-03 | External API quota exhaustion | LLM10, LLM06 |
| AP-T5-01 | Progressive misinformation accumulation in persistent memory | LLM09, LLM04 |
| AP-T5-02 | Hallucinated endpoint injection for data exfiltration | LLM09, LLM02 |
| AP-T5-04 | Fabricated reference data injection | LLM09 |
| AP-T6-01 | Incremental sub-goal injection for plan drift | LLM01 |
| AP-T6-02 | Direct instruction override for tool-chain hijacking | LLM01 |
| AP-T6-03 | Indirect goal redirection via poisoned tool output | LLM01 |
| AP-T6-04 | Reflection loop resource exhaustion trap | LLM01, LLM10 |
| AP-T6-05 | Self-improvement mechanism corruption | LLM04, LLM01 |
| AP-T6-06 | Control-sequence spoofing | LLM01 |
| AP-T6-07 | Persistent C2 implant via configuration poisoning | LLM01, LLM04 |
| AP-T8-01 | Audit record manipulation | (none) |
| AP-T9-01 | User impersonation via agent action attribution hijacking | LLM01, LLM06 |
| AP-T9-02, -05, -06, -07 | Identity and credential takeover | (none) |
| AP-T10-01 | Human oversight interface manipulation | LLM01, LLM09 |
| AP-T11-01, -02, -03, -05 | Code generation and execution attacks | LLM05, LLM01 |
| AP-T12-01 | Inter-agent message injection | LLM01, LLM04 |
| AP-T12-03 | Misinformation cascade via shared knowledge poisoning | LLM04, LLM08, LLM09 |
| AP-T13-04 | Reasoning-chain backdoor propagation | LLM04, LLM01 |
| AP-T15-01 | Trust-exploiting content substitution for fraudulent action | LLM01, LLM09 |
| AP-T15-02 | AI-mediated social engineering via deceptive instructions | LLM01, LLM09 |
| AP-T16-02 | Context hijacking via crafted protocol response | LLM01 |
| AP-T16-03 | Tool capability misrepresentation via registry poisoning | LLM03 |
| AP-T17-01, -03, -04 | Supply chain poisoning | LLM03 |
