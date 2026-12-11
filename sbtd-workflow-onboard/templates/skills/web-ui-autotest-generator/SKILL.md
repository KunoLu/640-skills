---
name: web-ui-autotest-generator
description: 从前端和后端源码中生成可维护的 Web UI 自动化测试。适用于分析页面、路由、组件、接口、用户流程，生成 Playwright UI 测试，运行测试，生成中文报告，并自检页面功能和跨页面逻辑是否被独立测试资产覆盖。 Generate maintainable Web UI automated tests from frontend and backend source code. Use for analyzing pages, routes, components, APIs, and user flows; generating and running Playwright UI tests; producing Chinese test reports; and checking whether page features and cross-page logic are covered by independent test assets.
disable-model-invocation: true
---

# Web UI 自动化测试生成器

本技能仅显式调用，不自动运行。仅检查现有回归时，直接使用项目原生命令。

把 Web 项目整理成可脱离本 Skill 独立运行的 UI 自动化测试资产。默认 Playwright + TypeScript。目标仓库已有稳定 UI 测试框架时，沿用该框架。

字段、路径、生成规则和报告边界只维护在 [输出契约](references/output-contract.md)。评分只维护在 [覆盖率规则](references/coverage-rubric.md)。起始文件在 `assets/templates/`。

## 工作流程

1. 检查项目结构、包管理器和已有测试。完成：已知框架、鉴权方式和现有约定。
2. 分析前端路由、页面、组件、状态和接口。有后端、OpenAPI、Swagger 或 Apifox 时补契约。完成：页面、功能、接口和跨页面流程可映射。
3. 按输出契约的路径门生成并复核 `tests/e2e/manifest/` 清单和选择器审计。完成：这三份 JSON 不在项目根目录。
4. 用 `assets/templates/` 生成 Page Object、fixture、spec 和需要的 CI。完成：资产可独立运行。
5. 条件允许时运行测试。失败则按输出契约做短修复循环，再检查覆盖率。完成：已执行，或写明阻塞。
6. 按覆盖率规则自检，并写中文报告。完成：执行结论、覆盖缺口和视觉验收分开记录。

## 路径门

脚本默认 `--out` 仍可能写项目根。完成路径只有 `tests/e2e/manifest/`。

```bash
mkdir -p tests/e2e/manifest
python3 path/to/web-ui-autotest-generator/scripts/generate_manifest.py --root . --out tests/e2e/manifest/ui-test-manifest.json --pretty
python3 path/to/web-ui-autotest-generator/scripts/audit_selectors.py --root . --out tests/e2e/manifest/ui-selector-audit.json --pretty
python3 path/to/web-ui-autotest-generator/scripts/check_coverage.py --root . --manifest tests/e2e/manifest/ui-test-manifest.json --selector-audit tests/e2e/manifest/ui-selector-audit.json --tests-dir tests/e2e --out tests/e2e/manifest/ui-test-coverage.json --pretty
python3 path/to/web-ui-autotest-generator/scripts/analyze_failures.py --report tests/e2e/reports/results.json --out tests/e2e/manifest/ui-test-repair-plan.json --pretty
```

根目录若出现 `ui-test-manifest.json`、`ui-selector-audit.json` 或 `ui-test-coverage.json`，先移入 `tests/e2e/manifest/` 并更新引用，或把 `Web UI test assets` 标为 `blocked`。`ui-test-repair-plan.json` 是运行时产物，默认检查 `tests/e2e/manifest/ui-test-repair-plan.json`，不要当长期资产提交。

## 视觉验收

针对 UI 关键路径导出真实渲染的 PNG 或视频关键帧，打开图片检查裁切、断行和越界。在验收记录中写入截图路径；无法采集时写明实际原因，不判视觉验收通过。不得用 DOM 或源码替代阅图。

## 报告与证据

- 正式执行汇总先加载已安装 [run-summary.zh-CN.md.template](../project-validation/references/run-summary.zh-CN.md.template)，与命名 native 报告同 stem。Playwright 正式快照默认是 `tests/e2e/reports/html/playwright-report-{feature_file_name}-{branch_slug}-{YYYY_mm_dd}-{HH_MM_SS}.html` 加同 stem `.md`。`results.json`、`junit.xml` 和 `index.html` 不能当 stem。
- `tests/e2e/reports/summary.md` 只是覆盖率评估入口，用 `assets/templates/summary.zh-CN.md.template` 作附录。它不替代每轮命名汇总。
- 未执行必须写“未执行”。`Final Test Report: generated` 只表示文件存在。通过与否看 `Final Full Rerun`。runner 没有 native 报告时，报告和汇总标 `blocked`，并写实际原因。
- 正式范围不用 `rtk` 缓存冒充报告。只出终端的诊断命令不能满足最终报告门。
- PR 或知识库证据另记 evidence source、repository key、raw source ref、完整 SHA、worktree、`Source Revision`、环境对齐和发布状态。`branch_slug` 不是版本身份。dirty 工作树保持 `local-only`。历史报告只可另存标注预览，不改写成新运行。

## 完成标准

- 测试套件和 `tests/e2e/manifest/` 下的清单、选择器审计、覆盖率已经存在，或阻塞原因已经写明。
- 测试已执行并修复，或报告了明确阻塞。中文报告给出可独立重跑的命令。
- 可见 UI 的验收保留真实 PNG、关键帧或同等画面的截图路径；无法采集时保留实际原因。
