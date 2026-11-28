### Antigravity Panel

- Skills use the `ag-` prefix under `.agents/skills/ag-*/SKILL.md`: `ag-orchestrate-book`, `ag-crawl-book`, `ag-translate-book`, `ag-check-translation`, and `ag-export-book`.
- Agent definitions live under `.agents/agents/` (`ag_translator` and `ag_metadata_translator`).
- Use `run_command` for CLI commands.
- Use `view_file` for bounded file inspection.
- Antigravity CLI serves as the initial agent execution backend for the orchestrator (`ag_translator` and `ag_metadata_translator`).
