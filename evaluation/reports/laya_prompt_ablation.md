# Is zero-shot Laya's `no_action` collapse a prompt artifact? (exploratory)

Base English checkpoint `convaiinnovations/laya` @ pinned revision 55cf4c4ebb, MPS on a laptop. The same 12 simulator incident briefs, each asked
with and without the hypothesis engine's diagnosis in the text (24 questions), under six menu wordings/orderings. Menu: restart, rollback, scale,
clear_cache, no_action. Truth: the scenario's fix set, or no_action for the three escalation scenarios. Random over 5 options is ~20%; always
answering `restart` scores 42% on the 12 scenarios.

| menu variant | correct | what Laya picked |
|---|---|---|
| V0 current (no_action last, "escalate to a human" wording) | 6/24 (25%) | no_action x24 |
| V1 no_action listed first | 6/24 (25%) | no_action x24 |
| V2 neutral no_action wording ("none of the above applies") | 6/24 (25%) | no_action x24 |
| V3 no no_action option (4-way; fixable scenarios only) | 5/18 (28%) | rollback x12, scale x3, clear_cache x2, restart x1 |
| V4 runbook-style "when to use" descriptions | 6/24 (25%) | no_action x20, scale x4 |
| V5 V4 with no_action first | 6/24 (25%) | no_action x20, scale x3, restart x1 |

Reading: the behaviour does not move with wording or order, and without `no_action` it mostly says `rollback` regardless of the incident. The
answers do not track the evidence. "No change under six prompts" is not proof that no prompt works, and n=12 incidents is small, but it is
consistent with Laya's own docs, which put the base checkpoint at 0.36 accuracy on its typed-decisions benchmark (0.77 after fine-tuning).
The 6/24 are the three escalation scenarios, which a constant `no_action` answer gets right by construction.
