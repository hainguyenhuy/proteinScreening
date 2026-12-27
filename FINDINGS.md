# Findings: where the code diverges from the project idea

Scope: does the code in `proteinScreening/` follow the design in
[README_PROCESS.md](README_PROCESS.md) and `rsi-protein-original.svg`? Below are the issues
only — what diverges and the evidence, not how to fix it.

Verified against the code and the `runs/experiment-2/` data (150 tasks). Every quantitative
figure was recomputed from that run.

### A. The graph is not a multi-evidence graph
1. `contracts.graph` (contracts.py:57-71) fixes `query/nodes/contexts/sources` as `@constants`;
   the Explorer only picks one relation label per edge plus <=4 limitations. `evidence.expand`/
   `records` + `graph.ingest` assemble everything mechanically. The Explorer does not "build"
   or "connect" the graph the way README_PROCESS.md and the SVG describe.
2. The graph is a star: every edge is `target -> Nk` (a raw tool row). There are no
   partner / RNA / DNA / pathway / cell-type / compartment nodes and no edges between non-target
   nodes, so SVG relations like `Belongs_to` / `Localized_in` are absent.
3. Context does not reach every layer. Data: **1712 edges — 213 molecular + 931 relational all
   `context_id=null`, 568 conditional each with a 1-node context.** The README A-vs-B example
   (localization in cell A, complex link in cell B) cannot be represented, and the cell-type
   check in the Executor/Bio prompts has no data to act on.
4. The connector path the design implies (`Connection`, `GraphPlan`, `Graph.connect`,
   `Graph.build`, `Graph.conflict`) is dead code; `toolbox.run` never builds cross-layer links.

### B. The Executor and reviewers have nothing to review
5. The Executor has no real action trace. `execute()` (pipeline.py) logs `read_graph` (edge IDs
   only), then re-emits its own output as `report_functions[i]`; nothing records how evidence
   was used.
6. Reviewers do not "check every detailed action" (README). `review()` takes one proposal per
   reviewer, with no per-action verdict and no gate that all actions were covered.
7. `RUNNING.md` is partly stale relative to the current artifacts (`round-N/`, `H1..H3`).
   (The specific "explorer-graph-N.json" reference claimed elsewhere was NOT found.)

### C. Loop 1 barely evolves the harness
8. 600/600 reviewer decisions are `PROPOSE`, zero `KEEP_BASE`; `tool_guidance` = 87.8% of edits;
   plugins never edited; scripts edited only 2 times (and 2 Chair-adopted). README says all seven
   components can evolve; in practice one does. (The "+0.003 score" figure was not independently
   reverified.)
9. Scripts and plugins are config, not code. `programs.py` parses a script into 1-6 literal tool
   calls ("Never execute model-supplied Python"); a plugin is one of
   `deduplicate/direct_only/small_pages` or a `scope:key=value` rule. This is weaker than the
   "executable scripts" and "runtime plugins" the README/diagram describe.
10. The Explorer cannot react within a round. Default `steps=1` (experiment.py / CLI) means the
    first batch (<=6 calls) is chosen before any result is seen; "if a call fails, inspect the
    error" can only apply between rounds.

### D. Loop 2 (Improvement Library) has collapsed
11. `runs/experiment-2/experience.json` is at version 149 with only 2 entries (refs 149/146,
    grown because `update_experience` (pipeline.py:204) appends the task reference on every
    rewrite — so `confidence` reflects bookkeeping, not evidence).
12. Several lesson fields are truncated mid-word, from the schema caps in `contracts.reflection`
    (trigger 260 / lesson 360 / check 260 / exception 240).
13. L002 leaks answer-derived text ("ribosomal protein vs DNA endonuclease", "DNA cleavage and
    ROS reduction" — the RPS3 pair); the 5-word + regex leak filter misses the paraphrase.
14. Lessons ask for things the Explorer cannot do: L002 "create a conditional node", L003 relation
    `characterizes` (not in the allowed enum) and node-splitting (the application makes nodes).
    L003 even triggers on `uniprot_get`, which is in `EXCLUDED`.
15. Only text lessons are stored; the reusable harness components the README/SVG promise
    ("Reusable harness, Insights, Evidence, Lessons") are never persisted.

### E. The Chair does not write the final report
16. `investigate()` uses `range(1, rounds+2)` and reviews only `if index <= rounds`; the final
    pass has no review and `report.json` is the Executor's last output (`report_frozen`). README
    says "the Chair reports the proposed function", and its example has the Chair downgrade an
    unconfirmed function.

### F. Doc / spec inconsistencies
17. `agent_prompts/explorer.md` describes an `experience` input (hard-blocked at `llm.py:230`) and
    tells the Explorer to "return a full graph" with fields the schema forbids.
18. README_PROCESS.md line 11 has a stray "A Python function that calculates net revenue."
19. The SVG/README list "pathways" under relational evidence, but `reactome`/UniProt-function
    tools are excluded in `toolbox.EXCLUDED` for anti-leakage — the docs do not state this, so
    spec and code disagree.
20. README says one lesson entry per task; `contracts.reflection` caps at 2 (`items(entry, 2, 1)`).
21. Legacy modules (`legacy_pipeline.py`, `legacy_review.py`, `legacy_prompts.py`) and unused
    symbols (`Compose`, `Connection`, `ask`, `GraphPlan`, `Hypothesis`) are still shipped and
    transitively imported via `audit.py`.
22. Not verified: the README states an Experience -> reviewers arrow that the SVG may not draw.

### Severity
The most damaging are **A** (no real multi-evidence graph — the central promise) and **D** (the
Improvement Library has degenerated to two truncated, partly answer-leaking, partly impossible
lessons). Issues **B, C, E** largely follow from **A** (the graph being a star). **F** is
cosmetic / documentation.
