# Third held-out suite authoring record

This suite was authored by an isolated scenario author. The only project source
contents inspected were the full `simulator/sim.py`, the full public `orbit/tools.py`, and lines
1–22 of `evaluation/scenarios.py` containing the Scenario dataclass. The parent
provided the public category vocabulary: deployment, configuration, database,
cpu, memory, cache, dependency, network, unknown. No diagnosis, agent, hypothesis,
graph, policy, runbook, previous scenario definitions, benchmark results, working
changes, git diff, or git history were inspected. ORBIT was not executed. No
subagents, external API calls, secrets, Docker, or paid model requests were used.

The output is `evaluation/heldout3_scenarios.py`. Its `SCENARIOS` tuple and
`heldout3_scenarios()` list accessor expose exactly 100 cases:

| Group | Count | Design |
|---|---:|---|
| single | 20 | Distinct local failures: deployments, configurations, retained database leases, CPU admission pressure, retained buffers, and invalid cache entries |
| decoy | 20 | Independent failures with harmless releases before or after degradation, both same-service and other-service timelines |
| combined | 20 | Two fault specifications per case, with same-service and cross-service combinations, staggered onset, overlapping metrics, and independent evidence |
| ood | 20 | Ten faults removable with available actions and ten persistent faults outside the action contract |
| control | 20 | No injected faults; varying harmless rollout histories, observation intervals, services, and measurement jitter |

There are 100 new `h3_` FaultSpec types: 20 single, 20 decoy, 40 combined
components, and 20 unfamiliar types. Every fault uses new authored operational
evidence. The opaque `h3_case_NNN` identifiers disclose no root cause. Registry
keys are not placed in messages. Logs describe observed lease, queue, payload,
protocol, storage, or peer failures; they do not tell the agent which action to
take. Trace annotations include child-span errors even on lower-error-rate
cases where the simulator may otherwise generate no failing root span.

Categories describe the authored mechanism, not an inference from any diagnosis
implementation. For change faults, the causal deployment or configuration is
recorded through FaultSpec.change and removed by the simulator's matching
rollback behavior. For ordinary faults, only actions in FaultSpec.fixed_by can
remove them. The fix tuple is derived mechanically from those declarations.
Empty fixed_by plus no change means no available tool can remove the persistent
fault, so fix is empty. Controls have an empty tuple and control=True. No
unfamiliar fault is made transient merely to permit eventual success.

For combined cases, categories is the deduplicated set of both real causes and
category is its first member. Fix is the union of action types that actually
remove at least one component. Full recovery requires removing both components
with the appropriate service parameters, sometimes multiple calls and multiple
action types. A type-only fix tuple cannot express per-service or sequence
correctness, and must not be interpreted as proof that a single call fully
remediates the incident. Even same-action cross-service cases need both service
calls. Same-service faults with a common action are both cleared by one call.

Reproduction uses independent seeds `730003 + 103*i` for zero-based case index
`i`, the stored scenario.noise, and fixed virtual seed_time 1800000000.0. The
optional make_sim helper sets these values; setup advances virtual time only
and has no external randomness. Setup emits baseline history, applies supported
injections and harmless changes, and lets each persistent incident develop.
No fault types overlap trace edits within a pair, avoiding sensitivity to the
simulator's set iteration order. Reproducibility covers equal observation/action
sequences: simulator RNG consumption depends on which waits occur.

The simulator is a deliberately constrained model: messages are templates,
resource metrics lag with a 30-second constant, custom span durations are fixed,
and ordinary remedial tools simply clear explicitly declared FaultSpec types.
The unfamiliar labels and action bindings are authored mechanics, not a claim
that the corresponding production failures always respond that way. Repeated
combined families have new per-pair lane/budget evidence, severities, service
placements, and onset order, but the small public metric and tool spaces impose
structural similarities. Healthy controls use simulator-provided health logs
and traces, with no invented background alarms. Without viewing earlier suites,
the author can ensure independent construction but cannot certify that every
operational idea has never appeared elsewhere.

Validation is restricted to parsing the suite, executing it against the allowed
simulator and an isolated reconstruction of the public Scenario dataclass, and
checking counts, seeds, supported metric/span shapes, observed fault removal,
and healthy recovery after complete mechanically derived remediation. No
evaluation.scenarios module body or diagnosis package is imported for author
validation. No benchmark outcomes are generated or inspected.

The simulator-only validation passed: 70 fault cases fully recover after all
required service-specific actions, ten unsupported cases persist through the
available ordinary actions, and all twenty controls have healthy latent metrics.
Each replayed setup produced identical metrics, logs, and traces for equal seeds.

Read-boundary qualification: the first validation script read the schema file
into memory before selecting its first 22 lines. The remaining file contents
were never displayed, inspected, parsed, or executed. This is a stricter byte-read
boundary deviation even though no extra scenario information entered authoring.
The final validation uses a line-limited read. No prior-scenario or diagnosis
information was used, and this qualification was disclosed to the parent.
