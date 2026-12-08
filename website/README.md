# MaaS public API documentation

Docusaurus site for customers of the hosted MaaS API. English is the source
language, and Simplified Chinese has matching pages.

This is the single customer documentation site for MaaS and its standalone
client. English pages live in the repository's `docs/`; Chinese translations
live in `website/i18n/`. Only those curated pages and `website/static/` enter
the build. The closed service repository, its operator guides and model-server
configuration are not build inputs. Building the site requires no Python SDK,
GPU, API key or running inference service.

## Local development

Use Node.js 20 or newer (Node 22 recommended) and npm.

```bash
cd website
npm ci
npm start
```

Open http://localhost:3000. The development server serves one language at a time:

```bash
npm run start:zh
```

Open http://localhost:3000/zh-CN/. To use another port, append `-- --port 14022`.
The default host is loopback. For a remote development machine, forward the port:

```bash
ssh -L 3000:127.0.0.1:3000 <user>@<development-host>
```

Then open the same localhost URL on your own computer. If you deliberately need
LAN access, run `npx docusaurus start --host 0.0.0.0` on a trusted network.

## Preview the complete bilingual build

```bash
npm run build
npm run serve
```

Open http://localhost:3000 for English and http://localhost:3000/zh-CN/ for Chinese.
On a deployment machine that should accept remote connections on port 14022:

```bash
npm run serve -- --host 0.0.0.0 --port 14022
```

Allow that port in your host's network configuration. This only serves the
documentation build. It does not start MaaS inference or a robot controller.
The production build includes both languages and the generated local search
index. Search is best checked against this production preview.

## Static deployment

Upload **only `build/`** to a static host. No Node server or API key is needed
to serve the exported files. The generated `build/zh-CN/` tree is the Chinese
site. Preserve directory index files and assets.

Enable Brotli or gzip for HTML, JavaScript, CSS, and search JSON on the host.
Use long-lived immutable caching for hashed files in `assets/`; allow HTML and
unhashed files to refresh. `npm run serve` is a functional local preview, so its
uncompressed responses are not representative of an optimized static host.

Configure the real documentation hostname when building:

```bash
DOCS_URL=https://docs.your-domain.example npm run build
```

For a subpath such as `https://your-domain.example/maas/`:

```bash
DOCS_URL=https://your-domain.example DOCS_BASE_URL=/maas/ npm run build
npm run serve
```

`DOCS_URL` is the documentation origin, not the inference API address. Build
again after changing either URL setting. Replace the example origins with your
own before publication; the checked-in default deliberately uses `.example`.

## Editing

Paths below are relative to the repository root:

- English: `docs/<page>.md`.
- Chinese: `website/i18n/zh-CN/docusaurus-plugin-content-docs/current/<page>.md`.
- Navigation: `website/sidebars.ts`; translated labels live under `website/i18n/zh-CN/`.
- Homepage: `website/src/pages/index.tsx`; request diagram: `website/src/components/RequestPath/`.
- Site-wide typography and colors: `website/src/css/custom.css`.

Keep paired pages at the same relative path. Use document-relative Markdown
links in prose and Docusaurus `Link` in components, so links retain the current
locale and deployment prefix. Keep code examples identical between languages.

Customer content follows the standalone MaaS-client snapshot
`78f9b2ed595d5e64db47bfb80d7e00b5c259beb7` (both Python packages 0.2.0).
Install directly from a supplied client archive or a checkout. The endpoint
and API key are supplied per integration; discovery shows which routes that
key can access. The synthetic replay requires an authorized matching demo route.
Do not add backend deployment instructions, internal admin endpoints, or
unverified claims that a source change is deployed.

MaaS 101 uses the supplied endpoint and key for one authenticated inference
request through `PolicyClient`. It sends a downloadable synthetic observation
on an authorized matching route, or uses matching recorded data. It inspects
the response without executing targets. The old quickstart URL links to 101.

## Checks

```bash
npm run typecheck
npm run build
npx playwright install chromium
npm run test:browser
```

To check the default-root build without opening a preview port, use
`DOCS_OFFLINE_BROWSER=1 npm run test:browser`. The browser loads the generated
files through the test fixture instead of starting the preview server. The
normal mode above also checks the local HTTP preview used by CI.

In GitHub Actions, the pinned docs workflow calls `npm run build`. Its
`postbuild` script runs TypeScript checks, installs Playwright Chromium, and
runs the browser suite. For local builds, run the commands above separately.

The build checks document links. Browser tests cover the request-path control,
localized navigation, local search and the mobile reading layout. They use local
fixtures and run without API credentials. Before pushing, also run the protocol
and robot test suites listed in the [root contributor instructions](../AGENTS.md).
