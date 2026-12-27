# Experiment 4b

[Read the comparison](../../runs/experiment-4b/REPORT.md) or [open the standalone HTML report](../../runs/experiment-4b/REPORT.html). As in experiment 4, the private data and run artifacts stay under the ignored `runs/` directory.

## Generate the direct baseline

Run from the project root with the existing local llama.cpp server and Python environment. The script verifies the server’s model alias and Qwen3-1.7B Q8_0 weight identifier. Use a fresh directory to repeat the experiment.

```bash
source .venv/bin/activate
python -m experiments.experiment_4b.predict --port 18202 --out runs/experiment-4b-repeat
```

The predictor imports no screening modules. It reads the first 17 entries of the original experiment 4 manifest, checks completion and reads only the five fields of each target. It sends the literal question, two newlines and the target JSON. Each request has one user message. All settings, requests and responses are stored locally. Rerunning with the same output directory reuses the existing responses and verifies the frozen hashes.

## Reproduce the reported scores

The original 4b run already contains the frozen answers and hand-selected phrases. The commands below score those files without issuing model requests. The project’s existing `requirements-eval.txt` environment and local BioBERT model are needed.

```bash
export HF_HUB_OFFLINE=1 OMP_NUM_THREADS=12 OPENBLAS_NUM_THREADS=1
python -m experiments.experiment_4b.evaluate
python -m experiments.experiment_4b.control
```

For another run, prepare `activities.json` in that run directory before inspecting the references. Use a JSON object keyed by string task number. Select up to six short activity phrases in the answer’s order, at most 220 characters each, from text stripped of bold markers and backticks. Include target-specific primary and proposed roles even when uncertain or wrong. Exclude definitions, generic examples, copied sequences, denials, search advice and repeated wording. A target with no claims gets an empty list. This manual step adapts free text to the project’s activity fields and can influence the result. Then supply `--out runs/experiment-4b-repeat` to both analysis commands.

The evaluation first checks all frozen inputs, then reads the original module reports and references. The two prediction slots of `screening.score.score` hold direct Qwen and the module’s **final** activities. The CSV files name these arms explicitly. Every delta is module minus direct. The control compares each prediction list to every pair of reference descriptions in the cohort, retaining both references of a protein together.

The written review and the HTML template in `runs/experiment-4b` describe this specific run. To rebuild the local HTML file from the scores, raw answers and review notes, run `python runs/experiment-4b/render.py` with Jinja2 installed.
