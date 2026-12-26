# Skills

This directory holds the consolidated skills projected from
[Compass](https://github.com/jasondockery/compass), plus two local ones. The
projection is lock-verified via [`.compass/compass.lock.json`](../.compass/compass.lock.json):
run `node .compass/check-compass.mjs` to verify it, and re-project from a
validated Compass release instead of editing projected files. `.agents/skills`
and `.claude/skills` are the generated discovery adapters for the Compass
skills.

The repository's own skills are [docs-alignment](docs-alignment/SKILL.md) and
[command-efficiency](command-efficiency/SKILL.md). Groundwork Core owns shared
operational Markdown, skills specific to that guidance, and project scaffolds.
Installer procedures stay in their environment repositories.
