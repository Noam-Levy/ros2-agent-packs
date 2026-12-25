# 04: Add pinned external package sources

**What to build:** A developer can include an external package in the map by pointing to a local source path or Git repository and selecting a revision, then explore that source as part of the map without modifying it.

**Blocked by:** 02 — Explore node implementations and launch configuration.

**Status:** ready-for-agent

- [ ] The user can add a local path or Git URL and explicitly select a revision.
- [ ] Package and dependency metadata surfaces version candidates with the declaration source and preserves conflicts.
- [ ] The selected external source is treated as read-only and is visibly identified in the map.
- [ ] The external source contributes supported package, ROS, and C++/Python symbol details to the same navigation and evidence model.
- [ ] Source links for external code point to the selected local checkout or pinned repository revision.
