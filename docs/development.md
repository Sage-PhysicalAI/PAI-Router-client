---
title: "Develop MaaS-client and its documentation"
description: "Use the client Make targets, run CPU checks, and maintain the canonical English and Chinese documentation."
---

This repository contains the robot-side Python packages and the bilingual documentation site. Keep the robot packages independent of model serving: they must not import torch, vllm or gateway modules. The [installation guide](installation.md) lists the SDK source revision. For website commands, use a checkout that includes the site and its `website/package.json` scripts.

## Client environment and tests

In a client checkout with the implementation, the root Makefile manages a uv environment in `.venv`. The Python package targets use it directly, so you don't need to activate it. `PY_VERSION` defaults to `3.12` and `EXTRAS` to `jpeg`.

```bash
make help
make install-dev
make test
make check-deps
```

`install-dev` installs both packages in editable mode along with test dependencies. `test` runs the protocol and robot pytest suites. `check-deps` fails if torch or vllm is importable in that environment; use an isolated client environment for this check.

| Target | Purpose |
| --- | --- |
| `make venv` | Create the configured uv environment |
| `make install` / `install-dev` | Editable packages, optional extras, with or without test dependencies |
| `make test-protocol` / `test-robot` | Individual Python test suites |
| `make check` | Python tests, dependency check and documentation build |
| `make demo` | Local mock gateway and mock robot, then cleanup |
| `make robot-plugins` | List installed component kinds |
| `make robot-selftest` / `robot-check` | Check `ROBOT_YAML` components, without or with a gateway |
| `make robot-run` | Episode using `ROBOT_YAML`, `INSTRUCTION`, `MODE`, `STEPS` |
| `make scaffold NAME=myarm DOF=6` | Generate a plugin package |

For a different Python version or set of extras, pass the Make variables explicitly:

```bash
make venv VENV=.venv-arx PY_VERSION=3.11
make install-dev VENV=.venv-arx PY_VERSION=3.11 EXTRAS=realsense,jpeg
```

To run the all-mock example, use `make demo` with port 9100 free (or set
`DEMO_PORT` to another free port). `make robot-run MODE=dry_run STEPS=30` runs against the gateway in the selected file; it does not start a gateway. Set `ROBOT_YAML` to select a file other than the default mock configuration. A file for a real robot still opens hardware in `dry_run`. `robot-home`, `robot-ui`, `robot-detect` and `robot-sdk` wrap their corresponding [`robotctl` commands](sdk/robotctl.md). Follow [real-arm bring-up](guides/real-arm.md) for hardware work.

The client CPU workflow runs both pytest suites on Python 3.10, 3.11 and 3.12, checks the CLI entry point and verifies that server dependencies are absent. A new driver usually belongs in a separate [plugin](guides/plugins.md). Protocol changes must preserve compatibility within `maas-robot/1`; coordinate changes with the gateway maintainers and run the gateway tests before merging.

## Run and build the documentation

Use Node.js 20 or newer, with Node 22 recommended, and npm. From the client root:

```bash
make install-docs
make DOCS_PORT=14022 docs-serve
```

The English preview is available at [localhost:14022](http://localhost:14022). For the Chinese preview, run this from `website/`:

```bash
npm run start:zh -- --port 14022
```

After changing branches, rerun `make install-docs` (or `npm ci` in `website/`). If Docusaurus cannot resolve the local search theme, reinstall from the lockfile before retrying the build.

Use one preview at a time on that port. Build and preview the static site to check both languages with local search:

```bash
make docs-build
make DOCS_PORT=14022 docs-preview
```

`docs-preview` builds before serving. Open `/` for the English homepage or `/zh-CN/` for Chinese. To open the introduction directly, use `/docs/introduction/` or `/zh-CN/docs/introduction/`. Build output is `website/build`. Building or previewing documentation does not start an inference service or publish the site.

## Edit the paired pages

| Location | Content |
| --- | --- |
| `docs/<page>.md` | English source pages |
| `website/i18n/zh-CN/docusaurus-plugin-content-docs/current/<page>.md` | Matching Chinese pages |
| `website/sidebars.ts` | Navigation order and document IDs |
| `website/docusaurus.config.ts` | Site, locale and hosting settings |
| `website/src/pages/index.tsx` | Homepage |
| `website/src/components/` and `website/src/css/custom.css` | Shared components and visual styles |
| `website/static/examples/` | Downloadable Python examples |

Keep relative page paths and code samples aligned across languages. Add both locale pages and navigation entries together. Use relative Markdown file links for other guides so locale and deployment prefixes remain correct. Label Python, Bash, JSON and YAML fences accurately; check Python syntax and ensure complete examples use the documented client interface. This Docusaurus site can interpret MDX syntax in Markdown: keep literal angle brackets and braces inside code formatting where appropriate.

Include units for numeric parameters and limits in both languages.

## Check the documentation

From `website/`, check and build the site, then install Playwright's Chromium before running the browser suite:

```bash
npm run typecheck
npm run build
npx playwright install chromium
npm run test:browser
```

On Linux, use `npx playwright install --with-deps chromium` instead of the browser-only install if Chromium also needs system libraries. The browser suite starts or reuses a local preview on port 3100. The build checks links and anchors. Use separate checks for browser behavior and hardware.

Use `make docs-deploy` only to publish to a configured hosting destination when deployment is explicitly requested. Local checks do not require it. `DOCS_URL` sets the documentation origin and `DOCS_BASE_URL` its path prefix; neither is the inference gateway. Rebuild after changing them.
