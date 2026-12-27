"""Tool dispatch with the current Explorer checkpoint."""

from inspect import getmembers

from tools.conditional_tools import ConditionalTools
from tools.interactional_tools import InteractionalTools
from tools.molecular_tools import MolecularTools

from ..models import LAYERS, Plan
from ..storage import compact
from .programs import AUTO, plugin_rule, resolve_step

GROUPS = {
    "molecular": MolecularTools,
    "relational": InteractionalTools,
    "conditional": ConditionalTools,
}


def providers():
    return {
        name: layer
        for layer, kit in GROUPS.items()
        for cls in kit.providers
        for name, method in getmembers(cls)
        if hasattr(method, "example")
    }


# Tools the Explorer never sees or runs. They stay in tools/ because other tools, the setup
# scripts and the standalone tests call them. This is the one place the Explorer's set is cut.
EXCLUDED = frozenset(
    {
        # Duplicates swissprot_get, which reads a pinned local release.
        "uniprot_get",
        # The application resolves the protein before the Explorer starts.
        "uniprot_search",
        # Scale definitions are reference data, not evidence about the target.
        "aaindex_search",
        "aaindex_get",
        # No tool produces the embeddings these need.
        "faiss_create",
        "faiss_search",
        # string_partners resolves identifiers itself.
        "string_resolve",
        # Study catalog and design are navigation, not evidence.
        "atlas_studies",
        "atlas_design",
        # They return the function itself. tools/leakage_audit.py measured how often their output
        # shares words with the protein's reference function, beyond what other proteins' do.
        # UniProt FUNCTION text.
        "swissprot_get",
        # Pathway and reaction names state what the protein does. Their participants need an
        # event ID that only reactome_events supplies.
        "reactome_events",
        "reactome_participants",
        # The structure title names the protein or enzyme. pdb_structures and structure_summary
        # give the method, resolution and bound components without it.
        "pdb_entry",
    }
)


class Toolbox:
    def __init__(self, registry, target):
        self.registry = registry
        self.target = target
        self.schemas = {
            i["name"]: i["input_schema"]
            for i in registry.list_tools()
            if i["name"] not in EXCLUDED
        }
        self.layers = providers()
        self.seen = {}
        self.actions = []

    def partners(self, graph):
        """Only an actual positive interaction can bind a related-protein query."""
        if not graph or not self.target.accession:
            return {}
        partners = {}
        for eid in graph.choices()["evidence"]:
            if graph.edges[eid]["relation"] != "intact_interactions":
                continue
            row = graph.nodes[eid]["fact"]
            if row.get("negative") is not False or not row.get("interaction_id"):
                continue
            ids = {row.get(side, {}).get("identifier", "") for side in ("a", "b")}
            target = "uniprotkb:" + self.target.accession
            if len(ids) != 2 or target not in ids:
                continue
            other = (ids - {target}).pop()
            if other.startswith("uniprotkb:"):
                partners[eid] = {
                    "accession": other.split(":")[1],
                    "reference": row["interaction_id"],
                    "relationship": row.get("interaction_type") or "recorded association",
                }
        return partners

    def menu(self, harness, graph=None):
        menu = {key: [] for key in GROUPS}
        partners = self.partners(graph)
        for name, schema in self.schemas.items():
            required = schema.get("required", [])
            optional = [
                key + "?" + ("=" + "|".join(map(str, field["enum"])) if "enum" in field else "")
                for key, field in schema["properties"].items()
                if key not in required and (key != "related" or partners)
            ]
            label = name + "(" + ",".join(required + optional) + ")"
            menu.setdefault(self.layers.get(name, "custom"), []).append(label)
        menu["learned"] = harness["scripts"]
        if partners:
            menu["related_observations"] = partners
        return menu

    def choices(self, harness, graph=None):
        return {
            **{
                key: [name for name in self.schemas if self.layers.get(name) == key]
                for key in LAYERS
            },
            "tools": [*self.schemas, *harness["scripts"]],
            "schemas": self.schemas,
            "automatic": sorted(AUTO),
            "partners": list(self.partners(graph)),
        }

    def arguments(self, call, plugins):
        t = self.target
        properties = self.schemas[call.tool]["properties"]
        args = {
            k: v
            for k, v in call.args.items()
            if not (k.rstrip(":") in AUTO and v in (None, {}, "{}", ""))
        }
        auto = {
            "sequence": t.sequence,
            "accession": t.accession,
            "identifier": t.accession,
            "symbol": t.gene,
            "taxon": t.taxon,
            "protein_species": t.species,
        }
        for key, value in auto.items():
            if key in properties and value is not None:
                if key == "sequence":
                    args[key] = value
                else:
                    args.setdefault(key, value)
        if "species" in properties and call.tool in (
            "gencode_lookup",
            "trrust_regulation",
            "encode_experiments",
        ):
            args.setdefault("species", {9606: "human", 10090: "mouse"}.get(t.taxon, t.species))
        if "limit" in properties:
            args.setdefault("limit", 4)
            if isinstance(args["limit"], int):
                args["limit"] = min(args["limit"], 2 if "small_pages" in plugins else 12)
        if (
            "direct_only" in plugins
            and self.layers.get(call.tool) == "conditional"
            and "evidence" in properties
        ):
            args["evidence"] = "direct"
        for value in plugins:
            rule = plugin_rule(value, self.schemas)
            if rule:
                scope, key, val = rule
                if scope in (call.tool, self.layers.get(call.tool)) and key in properties:
                    args[key] = val
        if args.get("overwrite") or args.get("refresh"):
            raise ValueError("Automatic overwrites are disabled")
        return args

    def used_signatures(self):
        return {
            name: list(self.schemas[name]["properties"])
            for name in dict.fromkeys(a["tool"] for a in self.actions)
            if name in self.schemas
        }

    def run(self, plan, harness, graph, log):
        calls = []
        if isinstance(plan, Plan):
            for layer in LAYERS:
                call = getattr(plan, layer)
                if self.layers.get(call.tool) != layer:
                    raise ValueError(f"{call.tool} does not cover {layer}")
                calls.append(call)
        for call in [*calls, *plan.calls]:
            if call.tool in harness["scripts"]:
                steps = harness["scripts"][call.tool]
                log.action("explorer", "script", name=call.tool, steps=steps, args=call.args)
                previous = []
                for step in steps:
                    try:
                        resolved = resolve_step(step, previous, graph)
                    except (TypeError, ValueError) as exc:
                        log.action(
                            "explorer", "script_stopped", name=call.tool, step=step, error=str(exc)
                        )
                        break
                    previous = self.invoke(resolved, harness, graph, log, call.tool)
            else:
                self.invoke(call, harness, graph, log, "plan")

    def invoke(self, call, harness, graph, log, origin):
        name = call.tool
        layer = self.layers.get(name, "molecular")
        args = call.args
        ids = []
        try:
            if name not in self.schemas:
                raise ValueError("Unknown tool")
            args = self.arguments(call, harness["plugins"])
            plain = self.arguments(call, [])
            if "related" in args:
                partners = self.partners(graph)
                eid = args["related"]
                if not isinstance(eid, str) or eid not in partners:
                    raise ValueError("Supply an observed partner ID or omit related for the target")
                args["related"] = plain["related"] = partners[eid]
            if args != plain:
                log.action(
                    "explorer",
                    "plugin",
                    tool=name,
                    plugins=harness["plugins"],
                    changed={k: v for k, v in args.items() if plain.get(k) != v},
                )
            key = (name, compact(dict(sorted(args.items()))))
            if "deduplicate" in harness["plugins"] and key in self.seen:
                ids = self.seen[key]
                result = {"cached": True, "ids": ids}
            else:
                result = self.registry.call(name, args)
                if result["ok"]:
                    ids = graph.ingest(name, layer, args, result["result"], log.round)
                    self.seen[key] = ids
        except ValueError as exc:
            result = {"ok": False, "error": {"message": str(exc)}}
        log("tool", origin=origin, tool=name, arguments=args, result=result, ids=ids)
        args = {k: ("@sequence" if k == "sequence" else v) for k, v in args.items()}
        action = {
            "round": log.round,
            "layer": layer,
            "tool": name,
            "args": args,
            "ids": ids,
            "origin": origin,
        }
        if "error" in result:
            action["error"] = result["error"]
        elif result.get("cached"):
            action["cached"] = True
        self.actions.append(action)
        log.action("explorer", "tool", **action)
        return ids
