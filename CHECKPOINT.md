# Verified build checkpoint

The MongoDB build and source audit finished on 2026-12-30. All 702 MoonProt IDs are accounted for and there are no pending transfers or writers. The [dataset notes](DATASET.md) describe the 514 mapped graphs, 169 isolated graphs, 19 unresolved records and provisional sequence sources.

- [Coverage table](data/coverage.csv)
- [Machine-readable audit](data/coverage.json)
- [Build and run guide](README.md)

The full source audit compared stored STRING neighbors and confidence scores with the downloaded release, checked the ProteinKG25 annotations and reverse links, recomputed two-hop membership and edge counts, and checked the target mask and document fields. The offline suite passed 167 tests. Three optional integrations were skipped because they require extra data, tools or live services. No real experiment was run.

The local source caches, reports and code backup under `data/` are ignored by Git. Keep the caches when resuming in this workspace. The default preparation command reuses existing records. Supply an authenticated `MONGODB_URI` through the environment. No credentials are part of this checkpoint.
