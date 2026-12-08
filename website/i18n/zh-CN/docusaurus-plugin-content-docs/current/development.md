---
title: "开发 MaaS-client 及其文档"
description: "使用客户端 Make 目标、运行 CPU 检查，并维护统一的英文和中文文档。"
---

MaaS-client 仓库包含机器人侧 Python 包和双语文档站点。机器人包必须独立于模型服务，不得导入 torch、vllm 或网关模块。SDK 的源码版本见[安装指南](installation.md)。运行站点命令时，请使用包含站点源码和 `website/package.json` 脚本的工作副本。

## 客户端环境与测试

在包含客户端实现代码的工作副本中，根目录的 Makefile 用 uv 管理 `.venv` 环境。和 Python 包有关的 Make 命令会直接用这个环境，无需手动激活。`PY_VERSION` 默认为 `3.12`，`EXTRAS` 默认为 `jpeg`。

```bash
make help
make install-dev
make test
make check-deps
```

`install-dev` 以可编辑模式安装两个包，同时安装测试依赖。`test` 用 pytest 运行协议包和机器人包的测试。请在独立的客户端环境中运行 `check-deps`：如果能导入 torch 或 vllm，检查就会失败。

| 目标 | 用途 |
| --- | --- |
| `make venv` | 创建配置的 uv 环境 |
| `make install` / `install-dev` | 以可编辑模式安装软件包和可选依赖，按目标决定是否包含测试依赖 |
| `make test-protocol` / `test-robot` | 单独运行各 Python 测试套件 |
| `make check` | Python 测试、依赖检查和文档构建 |
| `make demo` | 本地 mock 网关与 mock 机器人，结束后清理 |
| `make robot-plugins` | 列出已安装的组件类型 |
| `make robot-selftest` / `robot-check` | 检查 `ROBOT_YAML` 组件，分别不使用或使用网关 |
| `make robot-run` | 使用 `ROBOT_YAML`、`INSTRUCTION`、`MODE`、`STEPS` 运行回合 |
| `make scaffold NAME=myarm DOF=6` | 生成插件包 |

要换用其他 Python 版本或可选依赖，可以显式指定变量：

```bash
make venv VENV=.venv-arx PY_VERSION=3.11
make install-dev VENV=.venv-arx PY_VERSION=3.11 EXTRAS=realsense,jpeg
```

确认 9000 端口空闲后，用 `make demo` 运行全模拟示例。`make robot-run MODE=dry_run STEPS=30` 会连接配置文件指定的网关，需事先启动网关。要换用其他配置文件，请设置 `ROBOT_YAML`，否则会使用默认的全模拟配置。如果指定真实机器人的配置，即使在 `dry_run` 下也会访问硬件。`robot-home`、`robot-ui`、`robot-detect` 和 `robot-sdk` 分别封装对应的 [`robotctl` 命令](sdk/robotctl.md)。硬件操作请遵循[真实机械臂调试流程](guides/real-arm.md)。

客户端的 CPU 检查会在 Python 3.10、3.11 和 3.12 上运行两套 pytest 测试，检查 CLI 入口，并确认没有引入服务端依赖。新驱动通常应放在独立的[插件](guides/plugins.md)中。协议变更必须保持 `maas-robot/1` 内的兼容性。修改共享协议时，请先和网关维护者协调，跑完网关测试再合并。

## 运行和构建文档

使用 Node.js 20 或更新版本（推荐 Node 22）和 npm。在客户端根目录运行：

```bash
make install-docs
make DOCS_PORT=14022 docs-serve
```

英文预览地址是 [localhost:14022](http://localhost:14022)。要预览中文版，请在 `website/` 中运行：

```bash
npm run start:zh -- --port 14022
```

切换分支后，重新运行 `make install-docs`（或在 `website/` 下运行 `npm ci`）。如果 Docusaurus 找不到本地搜索主题，先按锁文件重新安装依赖，再构建站点。

同一个端口一次只能运行一个预览。要同时查看两种语言并试用本地搜索，请构建静态站点再预览：

```bash
make docs-build
make DOCS_PORT=14022 docs-preview
```

`docs-preview` 会先构建站点，再启动预览。访问 `/` 打开英文首页，访问 `/zh-CN/` 打开中文首页。也可以用 `/docs/introduction/` 或 `/zh-CN/docs/introduction/` 直接打开简介。构建结果在 `website/build`。构建或预览文档不会启动推理服务，也不会发布站点。

## 同步编辑两种语言的页面

| 位置 | 内容 |
| --- | --- |
| `docs/<page>.md` | 英文源页面 |
| `website/i18n/zh-CN/docusaurus-plugin-content-docs/current/<page>.md` | 对应中文页面 |
| `website/sidebars.ts` | 导航顺序和文档 ID |
| `website/docusaurus.config.ts` | 站点、语言和托管设置 |
| `website/src/pages/index.tsx` | 首页 |
| `website/src/components/` 和 `website/src/css/custom.css` | 共享组件与视觉样式 |
| `website/static/examples/` | 可下载的 Python 示例 |

两个语言版本应使用相同的页面相对路径和代码示例。新增页面时，一起添加中英文页面和导航条目。链接到其他指南时，请用 Markdown 文件的相对路径，这样在不同语言和部署路径下都能跳转到正确的页面。给 Python、Bash、JSON 和 YAML 代码块标注正确的语言。检查 Python 语法，确认完整示例用的是文档介绍的客户端接口。Docusaurus 会在 Markdown 中解析 MDX 语法，尖括号和花括号需要按原样显示时，请用代码格式。

中英文版的数值参数和限制都应注明单位。

## 检查文档

在 `website/` 中检查并构建站点，然后安装 Playwright 的 Chromium，再运行浏览器检查：

```bash
npm run typecheck
npm run build
npx playwright install chromium
npm run test:browser
```

如果 Linux 缺少 Chromium 所需的系统库，请改用 `npx playwright install --with-deps chromium`，同时安装浏览器和系统依赖。浏览器检查会在 3100 端口启动本地预览；如果预览已在运行，就直接使用它。构建会检查链接和锚点，浏览器行为和硬件操作要另外验证。

本地检查无需发布站点。只有明确要求部署且已配置托管目标时，才使用 `make docs-deploy`。`DOCS_URL` 是文档站点的地址，`DOCS_BASE_URL` 是路径前缀，两者都不用于指定推理网关。改完请重新构建。
