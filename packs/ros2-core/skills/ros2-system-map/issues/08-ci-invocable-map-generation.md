# 08: Support CI-invocable map generation

**What to build:** A maintainer can invoke the same model-backed map-generation workflow from their own CI environment after merges and publish the resulting self-contained HTML separately, without requiring a provider-specific action or workflow from the skill.

**Blocked by:** 06 — Compare map revisions and trace potential impact.

**Status:** implemented

- [x] Map generation can run non-interactively with explicit source boundary, target environment, and output destination.
- [x] The generated revision identifies the merged source revision and supports comparison with an earlier map that the job supplies.
- [x] Descriptions are reused from the supplied earlier map. The command fails with a clear message when any description is still missing, because the job must have model access.
- [x] The skill documents the inputs and output needed for users to wire generation into their own CI jobs.
- [x] The skill does not ship or configure a CI definition, provider-specific action, workflow, or hosting setup.

Open: `spec.md` says that CI-generated maps link to the source at its pinned revision. This is not in the criteria above and is not implemented. Source links stay relative to the page, and `SKILL.md` says so.
