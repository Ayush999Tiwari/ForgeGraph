# Optional SCIP import for Cartograph

Cartograph can enrich its existing Tree-sitter index with references from a
pre-generated SCIP index. SCIP is an optional import source; ForgeGraph does not
run repository package managers, compilers, language servers, or SCIP indexers
during normal repository ingestion.

## Generate the sidecar

Generate a binary `index.scip` with the indexer appropriate for the repository.
Examples include:

- Python: `@sourcegraph/scip-python`
- TypeScript / JavaScript: `@sourcegraph/scip-typescript`
- Java / Scala / Kotlin: `scip-java`
- Rust: `rust-analyzer scip`

Convert the binary index to the JSON representation using the official SCIP CLI:

```bash
mkdir -p .forgegraph/scip
scip print --json index.scip > .forgegraph/scip/index.scip.json
```

Commit or otherwise include `.forgegraph/scip/index.scip.json` in the repository
snapshot that ForgeGraph ingests. The binary index itself is not imported.
ForgeGraph also accepts `.scip/index.scip.json`.

## Import behavior

- The importer accepts the JSON output of `scip print --json`, including the
  snake_case and camelCase field spellings used by SCIP JSON encoders.
- Only documents whose normalized repository-relative paths exist in the
  Cartograph snapshot are considered.
- SCIP definitions are matched to existing Cartograph symbols by name and
  source range. If Tree-sitter did not produce a corresponding symbol, a
  deterministic SCIP-backed symbol record is added to that file.
- Local references are marked resolved only when their SCIP symbol maps to a
  definition in the same index. External or missing definitions remain
  unresolved; the importer never guesses a target.
- When a sidecar is present, Cartograph performs a full source reparse for
  that ingestion so SCIP ranges map to current AST symbols and exact source
  byte offsets. This intentionally disables incremental reuse for that run.
- References are stored in the existing `SymbolReference` table with
  `reference_kind=scip_reference`. SCIP references are not mislabeled as
  compiler-confirmed function calls.
- The SCIP index's embedded source text is ignored. All source evidence
  continues to come from the repository snapshot parsed by Cartograph.
- Invalid or stale-looking document paths are rejected. A rejected optional
  SCIP sidecar does not prevent the normal Tree-sitter Cartograph index from
  completing; the index metadata records the rejection reason.

The importer is bounded to 50 MiB, 50,000 documents, and 2,000,000 occurrences.
Only one supported sidecar may be present in a repository snapshot.

## Scope and limitations

This is import-only integration. ForgeGraph does not install or execute
language-specific SCIP indexers, and SCIP coverage depends on the indexer and
its project configuration. Unresolved references are retained as unresolved.
A SCIP reference occurrence is a symbol use, not necessarily a call edge.
