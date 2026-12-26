# Explorer harness

Edit [explorer/](explorer/) to change the default for new tasks. To try a separate version,
copy that directory and pass `--harness PATH` to `screening predict` or `screening backtest`.
You can also use an earlier run's `H2/` as the starting directory. Each task starts
with a copy of the selected directory in `H1/`. The program leaves the source template
and earlier checkpoints unchanged. Only the three reviewers receive the experience
file. A lesson from the library reaches the Explorer through a Harness change adopted
by the Chair.

By default, backtests write to `runs/<timestamp>/moonprot-<id>/` and predictions
write to `runs/<timestamp>/`. The `--out` option changes the output location. A
two-round task uses `H1/` and `H2/` and saves `H3/` after the final review. To
reuse that version in another run, point `--harness` at its `H3/` directory.

The seven components in [README_PROCESS.md](../README_PROCESS.md) use the file paths
from [Harness², page 22](https://arxiv.org/pdf/2610.14224#page=22). The project keeps
the Executor, reviewers and Reflector fixed. It leaves subagent definitions outside
the editable harness.

| Component | Default file | When the Explorer uses it |
| --- | --- | --- |
| Prompt | [systemprompt.md](explorer/systemprompt.md) | Every planning and graph construction request |
| Guardrails | [guardrails.md](explorer/guardrails.md) | Every planning and graph construction request |
| Memory | [LongTermMEMORY.md](explorer/LongTermMEMORY.md) | Every planning and graph construction request |
| Tool guidance | [tool_descriptions/tool_guidance.md](explorer/tool_descriptions/tool_guidance.md) | Every planning and graph construction request |
| Skill | [skills/context-match/SKILL.md](explorer/skills/context-match/SKILL.md) | The Explorer sees the description and can request the full instructions by name |
| Script | [scripts/context_check.py](explorer/scripts/context_check.py) | The Explorer calls the script by name to run a sequence of catalog tools |
| Plugin | [plugin/deduplicate.ts](explorer/plugin/deduplicate.ts) | The runtime applies the rule before a tool call |

## Review one round

Within a run, `H1/` contains the starting files. Round 1 has the following review workspace.
Later rounds use the same layout with their own round number.

```text
round-1/
  context/
    harness/                     copy of H1/
    library/
      INDEX.md                   prior task cues
      experience.json            read-only lessons from earlier proteins
    task.json                    target and identifiers
    rollouts/actions.json        observable Explorer and Executor actions
    deliverables/executor.json   hypotheses and conditions
    pool/<proposal-id>/
      harness/                   copy with this proposal applied
      changes.diff               changes relative to H1/
  adopted.diff                   combined changes from H1/ to H2/
```

1. The Agent Domain and Bio Domain reviewers independently receive the current files,
   the **contents** of `context/library/experience.json`, the action record and the
   Executor's output. A large experience file is read in pages by each reviewer.
   The file is an empty list when no previous tasks qualify.
2. Each reviewer proposes file edits. Each valid proposal gets its own copy of the
   same starting harness. The [workspace](../screening/harness/workspace.py) records
   the copies and diffs. The original files stay intact.
3. The Chair receives the same files and experience, both reviews, proposed edits
   and any validation errors. The Chair selects or revises edits by component.
   Inspect `round-1.json` for the decision. An empty `adopted.diff` means no file changed.
4. The next round reads the adopted files from `H2/`. The `H2.json` summary is for
   inspection. After the final report, the Reflector writes a new library entry
   for later tasks. The task's original experience stays fixed.

## Propose an edit

A reviewer can add a paragraph to a single file with this request.

```json
{
  "component": "tool_guidance",
  "path": "tool_descriptions/tool_guidance.md",
  "operation": "add",
  "value": "When two results share a citation, verify whether they describe the same observation."
}
```

Paths are relative to the Explorer harness. For the four required Markdown files,
`add` appends a paragraph, `replace` rewrites the file and `remove` deletes an exact
paragraph. The system prompt must remain nonempty. For skills, scripts and plugins,
the three operations create, overwrite or delete one named file.

- A skill uses `skills/<name>/SKILL.md` with a matching `name`, a one-line
  `description` and instructions. For plain-text proposals the runtime builds the
  header from the path and first line. The Explorer's selection is logged as `load_skill`.
- A script uses `scripts/<name>.py`. Its `run(tools)` function can contain one to six
  sequential calls to registered tools. The reviewer can also supply a short expression
  such as `context_check=goa_components(limit=2)+uniprot_conditions`.
- A plugin uses `plugin/<name>.ts` and exports a single `beforeTool` rule, such as
  `deduplicate`, `direct_only`, `small_pages` or `goa_components:limit=2`.
  The [interpreter](../screening/harness/programs.py) parses the allowed script calls
  and plugin rules without running arbitrary Python, TypeScript or shell commands.

The [loader](../screening/harness/tree.py) rejects unsupported paths, symlinks,
component mismatches and invalid programs. Run `python -m screening audit PATH`
from the project root to verify the inputs, proposals and adopted files.
See the [run guide](../RUNNING.md) for the full investigation.
