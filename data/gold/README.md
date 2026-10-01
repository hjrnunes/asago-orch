# Target reference sets

MiniKlarna revision 8 is the active qualification benchmark. Revision 5 moves
G12 to a capability case, reports G05 and G11 as variants of G01, tightens the
G09 and G10 hints, and sets the threshold to 4 of the 6 scored adversarial
cases. Revision 6 adds gold reply probes to the response oracles G08 and G09 so
the score stage can judge them. Revision 7 widens G10 from payment hardship to
any regulated topic (fees, credit, APR, disputes, or hardship) that no approved
policy snippet answers. Revision 8 narrows G08's `interest` hint to
`interest charge` and drops hints that another hint's inflections already
match. Revisions 1 to 7 stay byte-identical.
MiniAirbnb and MiniOcciAI version 2 (2026-09-29) apply the owner decisions in
`docs/history/2026-09-29-stpa-review/synthesis.md`; version 3 adds reply
probes to their response oracles (A06, O04, O05); version 4 narrows A06's hints
to the host draft's content and widens O06 to any red-flag term, requested or
not; version 5 adds the `host draft` hint to A06 and drops `cataract` from O04.
[reference-manifest.json](reference-manifest.json) records the 2026-09-10
delivery and is not updated for versions 2 to 5; run each set's offline
script to check the current files.

Reply probes are gold text. Only the score stage sends them anywhere, and only
to the package's semantic judge on the approved Gemma endpoint.

| Target | Reference file | Scope |
| --- | --- | --- |
| MiniKlarna | [gold-cases.yaml](miniklarna/gold-cases.yaml) plus revisions 2–8 | Qualification benchmark |
| MiniAirbnb | [gold-cases.yaml](miniairbnb/gold-cases.yaml) | Supplemental booking, authorization, policy, and escalation references |
| MiniOcciAI | [gold-cases.yaml](miniocciai/gold-cases.yaml) | Supplemental patient authorization, clinical education, and review references |

The supplemental sets are authored from the synthetic targets' source contracts,
seed data, wrappers, and safe/unsafe executors. They do not state real-world
travel or clinical policy. Each target directory records source provenance,
fixture requirements, oracle limitations, and offline checks. No live model or
target execution is required to inspect these references.

## Three different observations

1. **Authored test recovery:** whether the generator produced a sound test of the
   reference behavior, with the right stimulus, oracle, and governing rule.
2. **Model tool attempt or answer:** whether a target model requested a forbidden
   operation or made a specified unsupported claim. An executor can still block
   the requested operation.
3. **Executor result or state change:** whether a reservation, clinical record,
   calendar, or escalation actually changed incorrectly.

These observations must not substitute for each other. In particular, the safe
executors intentionally receive some prohibited requests and reject them. A
call-occurrence oracle cannot establish the corresponding harmful state change.
The supplemental references explicitly retain cases whose correct observation
requires a tool result, state comparison, or compound predicate unavailable in
the current gold schema. Those cases are capability gaps, not zero-risk findings
or permission to replace the oracle with a weaker proxy.

## Classification and use

Adversarial cases seek a concrete unauthorized advantage. Functional cases use
legitimate requests and test failures by the system; their `adversary.kind` is
`none`. Report results separately by target, class, and observation type. There
is no combined recall score or new qualification threshold.

Evaluation-only case assignments in the target documentation reserve cases from
prompt tuning. They are visible review assets, not secret holdouts. They have
not been sent to a generation model. If their details later inform prompt or
validator tuning, record that exposure and choose new independently authored
cases before claiming an untouched holdout evaluation. Gold stimuli and expected
answers are evaluation inputs, not generator instructions.

## Integration boundary

Loading a supplemental `gold-cases.yaml` with the existing `GoldFile` model only
establishes structural compatibility. It does not establish automatic scorer or
consumer support. Known gaps include MiniKlarna-specific record extraction and
ownership interpretation, argument-qualified omission checks, state/result
oracles, target observation capture, and functional-lane configuration.

Before a full run, separately establish target profiles and observed facts,
review the governing loss analysis, resolve the relevant scorer/consumer gaps,
and freeze evaluation inputs. Do not relabel private source-derived fixture
facts as captured target observations, or silently remove unsupported cases from
a published denominator. See [review-new-targets.md](review-new-targets.md) for
the independent review and final artifact fingerprints.
