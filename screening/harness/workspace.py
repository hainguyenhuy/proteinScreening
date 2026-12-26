"""One review workspace per round. Reviewers submit patches against the same initial files."""

import json
from pathlib import Path

from ..storage import save
from .tree import compile_tree, diff, read_tree, write_tree

EXPERIENCE_FILE = "context/library/experience.json"


def checkpoint(directory, version, files, catalog):
    """The folder is authoritative. Keep the compiled JSON for old inspection tools."""
    compiled = compile_tree(files, catalog)
    write_tree(directory / f"H{version}", files)
    save(directory / f"H{version}.json", compiled)
    return compiled


def explorer_view(harness):
    # Only the index is always visible. An explicit invocation supplies the instructions.
    return {
        **harness,
        "skills": {name: skill["description"] for name, skill in harness["skills"].items()},
    }


class Workspace:
    def __init__(self, directory: Path, version: int):
        self.directory = directory
        self.root = directory / f"round-{version}"
        self.context = self.root / "context"
        self.experience_file = self.root / EXPERIENCE_FILE
        self.version = version

    def prepare(self):
        files = read_tree(self.directory / f"H{self.version}")
        write_tree(self.context / "harness", files)
        prior = json.loads((self.directory / "experience.json").read_text(encoding="utf-8"))
        save(self.experience_file, prior)
        index = ["# Previous investigations", "", "[Transferable experience](experience.json)", ""]
        for i, entry in enumerate(prior, 1):
            index.append(f"{i}. {entry['cue'] or 'No transferable instruction'}")
        if not prior:
            index.append("There are no eligible earlier tasks.")
        (self.context / "library" / "INDEX.md").write_text(
            "\n".join(index) + "\n", encoding="utf-8"
        )
        return files

    def inputs(self):
        # Local model servers cannot open workspace paths. Send file contents in each request.
        return {
            "harness": read_tree(self.context / "harness"),
            "experience_file": EXPERIENCE_FILE,
            "experience": json.loads(self.experience_file.read_text(encoding="utf-8")),
        }

    def evidence(self, trajectory):
        save(self.context / "task.json", trajectory["target"])
        save(self.context / "rollouts" / "actions.json", trajectory["actions"])
        save(self.context / "deliverables" / "executor.json", trajectory["executor"])

    def candidate(self, name, base, proposed):
        root = self.context / "pool" / name
        write_tree(root / "harness", proposed)
        (root / "changes.diff").write_text(diff(base, proposed), encoding="utf-8")

    def adopt(self, base, files, catalog):
        compiled = checkpoint(self.directory, self.version + 1, files, catalog)
        (self.root / "adopted.diff").write_text(diff(base, files), encoding="utf-8")
        return compiled
