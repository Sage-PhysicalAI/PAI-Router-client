# Agent entry points

This repository is the user-side client of [PJ-EAI/MaaS](https://github.com/PJ-EAI/MaaS).
Read the [README](README.md) first.

- Keep everything here free of vllm, torch and gateway imports: it runs on
  robot PCs. CI fails if `vllm` or `torch` gets installed.
- `packages/vla-maas-protocol` is shared with the MaaS gateway (a git
  submodule there). Protocol changes must stay backward compatible or bump
  the version in `vla_maas_protocol/version.py`; check them against the
  gateway tests in PJ-EAI/MaaS before merging.
- Real-arm bring-up is the [`vla-maas-deploy-robot`](.claude/skills/vla-maas-deploy-robot/SKILL.md)
  skill. Never move a real arm outside `dry_run` without the operator.
- Before pushing, run the protocol and robot pytest suites (see
  [.github/workflows/ci.yml](.github/workflows/ci.yml)).
