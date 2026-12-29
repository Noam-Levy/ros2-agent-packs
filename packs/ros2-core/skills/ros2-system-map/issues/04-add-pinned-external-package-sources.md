# 04: Add pinned external package sources

**What to build:** A developer can follow the system into the external packages it uses. The agent reads only the used parts, such as interface definitions and launched nodes, on the package's hosting site at a fixed revision, and the map shows them as external.

**Blocked by:** 02 — Explore node implementations and launch configuration; 03 — Inspect services, actions, interfaces, and QoS; 10 — Separate same-name nodes, leave out test code, and reuse descriptions.

**Status:** implemented

- [x] The map lists the external interfaces and launched packages that the selected source uses, with the evidence for each use.
- [x] Package and dependency metadata surfaces version candidates with the declaration source and preserves conflicts. The user confirms the revision.
- [x] The agent reads only the used files at the exact commit, without cloning, and gives them to the map command, which itself makes no network request.
- [x] The external parts use the same navigation and evidence model, are visibly identified as external, and link to the pinned revision.
- [x] When the files cannot be read this way, or the user wants the full package, the agent asks before it makes a temporary copy, treats it as read-only, and deletes it after the map is made.
- [x] Without consent or access, the package is shown as external and not read.

**Notes:** The command and the page are tested with fixtures. The steps that need the network (resolve a commit, read single files, make a temporary copy) are instructions in `SKILL.md`; they were not run, because the implementation had no network access.
