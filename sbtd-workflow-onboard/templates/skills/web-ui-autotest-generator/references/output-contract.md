# 输出契约

生成清单、覆盖率、失败修复计划和中文报告时，使用本文件。评分口径见 [覆盖率规则](coverage-rubric.md)。不要在本文件之外另写一套输出路径。

## 视觉验收

针对 UI 关键路径导出真实渲染的 PNG 或视频关键帧，逐张打开检查裁切、断行和越界。按场景、视口和状态记录截图路径；无法采集时写明实际原因，不判视觉验收通过。不得用 DOM 或源码替代阅图。trace 与 DOM 快照只能辅助排查。不要保留生产截图或含账号、密钥和隐私的画面。

## 路径门

可提交 JSON 只放在 `tests/e2e/manifest/`。脚本默认 `--out` 仍可能写项目根，示例和收尾都不能把根目录文件当成完成。

```bash
mkdir -p tests/e2e/manifest
python3 path/to/web-ui-autotest-generator/scripts/generate_manifest.py --root . --out tests/e2e/manifest/ui-test-manifest.json --pretty
python3 path/to/web-ui-autotest-generator/scripts/audit_selectors.py --root . --out tests/e2e/manifest/ui-selector-audit.json --pretty
python3 path/to/web-ui-autotest-generator/scripts/check_coverage.py --root . --manifest tests/e2e/manifest/ui-test-manifest.json --selector-audit tests/e2e/manifest/ui-selector-audit.json --tests-dir tests/e2e --out tests/e2e/manifest/ui-test-coverage.json --pretty
python3 path/to/web-ui-autotest-generator/scripts/analyze_failures.py --report tests/e2e/reports/results.json --out tests/e2e/manifest/ui-test-repair-plan.json --pretty
```

收尾必须确认这三份文件实际位于 `tests/e2e/manifest/`：`ui-test-manifest.json`、`ui-selector-audit.json`、`ui-test-coverage.json`。根目录若仍有同名文件，先移入 `tests/e2e/manifest/` 并更新引用，或把 `Web UI test assets` 标为 `blocked` 并说明原因。`ui-test-repair-plan.json` 是失败分析运行时产物，默认路径是 `tests/e2e/manifest/ui-test-repair-plan.json`，不要当长期资产提交。

默认测试资产布局：

```text
tests/e2e/
  pages/
  specs/
  fixtures/
  utils/
  reports/
    html/          # 命名 playwright-report-* 正式快照
    summary.md     # 仅覆盖率评估入口
  manifest/
    ui-test-manifest.json
    ui-selector-audit.json
    ui-test-coverage.json
playwright.config.ts
```

## `ui-test-manifest.json`

路径：`tests/e2e/manifest/ui-test-manifest.json`。

```json
{
  "project": {
    "name": "string",
    "frontendFramework": "string",
    "backendFramework": "string | null",
    "testFramework": "playwright"
  },
  "pages": [
    {
      "id": "string",
      "name": "string",
      "route": "string",
      "sourceFiles": ["string"],
      "authRequired": true,
      "permissions": ["string"],
      "uiElements": {
        "buttons": ["string"],
        "links": ["string"],
        "forms": [
          {
            "name": "string",
            "fields": [
              {
                "name": "string",
                "type": "string",
                "required": true
              }
            ]
          }
        ],
        "tables": [
          {
            "name": "string",
            "columns": ["string"],
            "rowActions": ["string"]
          }
        ],
        "dialogs": ["string"]
      },
      "apiDependencies": [
        {
          "method": "GET",
          "path": "/api/example",
          "trigger": "page-load | user-action | setup | teardown"
        }
      ],
      "flows": [
        {
          "name": "string",
          "steps": ["string"],
          "expectedResult": "string"
        }
      ],
      "proposedTests": [
        {
          "id": "string",
          "name": "string",
          "type": "load | happy-path | validation | error-state | navigation | permission | smoke",
          "priority": "P0 | P1 | P2"
        }
      ]
    }
  ]
}
```

## `ui-test-coverage.json`

路径：`tests/e2e/manifest/ui-test-coverage.json`。

```json
{
  "summary": {
    "routesDiscovered": 0,
    "routesCovered": 0,
    "testsGenerated": 0,
    "coverageLevel": "full | partial | smoke | missing | blocked",
    "scores": {
      "overallScore": 0,
      "pageCoveragePercent": 0,
      "featureCoveragePercent": 0,
      "apiCoveragePercent": 0,
      "crossPageFlowCoveragePercent": 0,
      "selectorStabilityScore": 0
    },
    "totals": {
      "expectedFeatureItems": 0,
      "coveredFeatureItems": 0,
      "apiDependenciesDiscovered": 0,
      "apiDependenciesCovered": 0,
      "crossPageFlowsDiscovered": 0,
      "crossPageFlowsCovered": 0
    }
  },
  "pages": [
    {
      "route": "string",
      "coverageLevel": "full | partial | smoke | missing | blocked",
      "score": {
        "expectedItems": 0,
        "coveredItems": 0,
        "coveragePercent": 0,
        "apiDependencies": 0,
        "apiDependenciesCovered": 0,
        "apiCoveragePercent": 0
      },
      "covered": [
        "page-load",
        "search",
        "create"
      ],
      "missing": [
        {
          "item": "string",
          "reason": "string",
          "suggestedTest": "string"
        }
      ],
      "testFiles": ["string"]
    }
  ],
  "crossPageFlows": [
    {
      "name": "string",
      "covered": true,
      "testFile": "string | null",
      "missingReason": "string | null"
    }
  ]
}
```

## `ui-selector-audit.json`

路径：`tests/e2e/manifest/ui-selector-audit.json`。

```json
{
  "summary": {
    "filesScanned": 0,
    "interactiveElements": 0,
    "stableElements": 0,
    "missingStableSelectors": 0,
    "selectorStabilityScore": 0,
    "selectorStabilityLevel": "high | medium | low"
  },
  "files": [
    {
      "file": "string",
      "interactiveElements": 0,
      "stableElements": 0,
      "missingStableSelectors": [
        {
          "file": "string",
          "line": 0,
          "element": "string",
          "tag": "string",
          "suggestedTestId": "string",
          "reason": "string"
        }
      ]
    }
  ],
  "recommendations": []
}
```

## `ui-test-repair-plan.json`

路径：`tests/e2e/manifest/ui-test-repair-plan.json`。它是运行时产物。

```json
{
  "summary": {
    "failedTests": 0,
    "categories": {
      "selector": 0,
      "timeout": 0,
      "assertion": 0,
      "auth": 0,
      "navigation": 0,
      "api": 0,
      "test-data": 0,
      "unknown": 0
    },
    "status": "passed | needs-repair"
  },
  "failures": [
    {
      "title": "string",
      "file": "string",
      "line": 0,
      "status": "string",
      "durationMs": 0,
      "category": "string",
      "message": "string",
      "suggestedFixes": ["string"],
      "artifacts": ["string"]
    }
  ],
  "nextIteration": {
    "priorityActions": ["string"],
    "rerunCommand": "string",
    "recommendedLoop": ["string"]
  }
}
```

`artifacts` 是 runner 附件路径，可包含 trace 等非图像文件。另在视觉验收记录中列出已查看的真实 PNG、关键帧或截图路径；没有画面时记录实际原因。trace、DOM 与源码都不替代阅图。

## 中文报告与证据

面向人的报告使用中文。正式执行汇总使用已安装 [run-summary.zh-CN.md.template](../../project-validation/references/run-summary.zh-CN.md.template) 的固定章节，并与每轮命名 native 报告同 stem。填写和生成后核验遵循 `project-validation`。不能用自由长段落或 JSON 代替结果表。

Playwright 正式快照默认在 `tests/e2e/reports/html/`，命名为 `playwright-report-{feature_file_name}-{branch_slug}-{YYYY_mm_dd}-{HH_MM_SS}.html`，并配同 stem `.md`。HTML reporter 的临时目录是 `tests/e2e/reports/.playwright-html-current/`，下一轮可能清空，不能当正式报告。`results.json`、`junit.xml`、`index.html`、`results.md`、`junit.md` 和 `index.md` 不能满足 `Run Summary MD: generated`。

`tests/e2e/reports/summary.md` 只作为套件覆盖率评估入口，覆盖率部分使用 `assets/templates/summary.zh-CN.md.template`，可作为执行汇总之后的附录。未执行必须写“未执行”，不得把静态覆盖率评分写成测试通过。

`Final Test Report: generated` 只表示命名报告文件存在。是否全绿由 `Final Full Rerun` 表示。runner 已产出 native 报告时，失败也要留下命名报告和同 stem 中文汇总。无法产出时，两项都标 `blocked` 并写实际原因。正式范围不用 `rtk` 缓存或只出终端的诊断命令充当最终报告。

PR 或知识库证据另记 evidence source、repository key、raw source ref、完整 commit SHA、worktree、`Source Revision`、环境对齐和发布状态。`branch_slug` 不是版本身份。dirty 工作树保持 `local-only`。历史报告只可另存为标注预览，不改写成新运行。不要写入真实账号、密钥、隐私或生产数据。

报告应包含：

- 生成了哪些测试资产和报告文件。
- 如何重新运行测试。
- 是否执行过测试，以及通过、失败或阻塞结论。
- 关键覆盖率缺口和总体评分。
- 选择器稳定性评分和主要改造建议。
- 失败时的分类和修复优先级。
- 仍需人工提供的账号、环境变量、测试数据或业务规则。
- 可见 UI 的真实 PNG、关键帧或同等画面的截图路径；无法采集时写实际原因。

## 发现与分析

先用内置脚本得到草稿，再对照项目代码修正。生成大量测试前，先修正错误的路由、页面和文件映射。源码高度动态时，补充业务名称、权限和接口映射。不要静默忽略覆盖缺口。

从 `rg --files` 开始，识别包管理器、前端框架、路由、页面根目录、复用控件、接口层、状态与鉴权、现有测试约定。优先沿用仓库风格。已有 Playwright 就扩展它。项目已稳定使用 Cypress 且用户未指定 Playwright 时，跟随 Cypress。

每个页面尽量识别路由和参数、标题、权限、主组件、可见控件、表单校验、表格操作、弹窗流程、空态、加载态、错误态、成功态、无权限态、跨页面跳转，以及页面加载或操作触发的接口。

选择器优先级：

1. `data-testid` 或项目已有测试 id。
2. 可访问角色和名称。
3. 表单 label。
4. 稳定可见文本。
5. 稳定组件属性。
6. 只有没有更好方式时才使用 CSS 选择器。

生成 spec 前先跑选择器审计。已有稳定选择器就使用。可访问信息足够时优先 role、label、text。关键元素缺少稳定选择器时写入 `missingStableSelectors`。只有用户同意修改产品代码时才补 `data-testid`。核心流程不能悄悄使用脆弱选择器。无法避免时，必须在中文报告中说明。

后端、OpenAPI、Swagger 或 Apifox 用于提取方法、路径、参数、响应、错误码、鉴权和数据生命周期。把接口映射回页面加载、搜索、表单、删除、下载和路由跳转。没有后端代码时，从前端客户端推断契约，并在必要时使用 route mock。

清单是生成和评审的事实来源。清单错误时先改清单，再扩展测试。清单描述页面、路由、功能、UI 操作、接口依赖、跨页面流程、建议场景，以及已覆盖和缺失项。

## 生成、鉴权与修复

新 Playwright 文件从 `assets/templates/` 起步：`page-object.ts.template`、`page-spec.ts.template`、`playwright.config.ts.template`、`auth-fixture.ts.template`、`package-scripts.json.template`、`github-actions-e2e.yml.template`。`summary.zh-CN.md.template` 只写覆盖率附录。执行汇总使用已安装 [run-summary.zh-CN.md.template](../../project-validation/references/run-summary.zh-CN.md.template)。

每个业务页面通常覆盖加载、核心控件、主内容、搜索筛选重置、支持的新增编辑删除、详情导航、必填校验、接口失败或空态，以及相关的无权限或未登录状态。跨页面流程单独写场景 spec，例如登录、新建、搜索、详情、编辑、回列表验证、删除。不要在单页测试里重复堆叠整条旅程。

避免脆弱测试：不断言用户看不到的实现细节，不依赖任意固定等待，不依赖未由 fixture 创建的顺序敏感数据，不绑定生成式 CSS 类名。应用支持 i18n 时，不假设固定中英文文本，先检查语言文件。测试数据优先用 API 做 setup 和 teardown，名称带时间戳或生成 ID，创建的数据要隔离并清理。清理有风险时，危险场景优先 mock。

Page Object 暴露用户语义动作，例如 `search`、`createUser`、`deleteUser`。包含 `goto`、核心 locator、常用动作、页面 ready 断言，以及表格、表单、弹窗的小型辅助方法。场景特有断言留在 spec。

页面需要登录时，优先复用项目鉴权 helper，其次 Playwright `storageState`，再次测试登录接口。没有稳定测试账号时，生成带占位说明的测试，并在报告中标记需要人工补充。不要写入真实生产账号或密钥。

执行命令沿用或合并 `test:e2e`、`test:e2e:ui`、`test:e2e:report`。条件允许时运行 `npx playwright test`。应用需要开发服务器时，使用仓库标准命令，并按需配置 `webServer`。依赖缺失且网络不可用时，仍然生成测试套件，并在中文报告写明未执行原因。

GitHub Actions 从 `assets/templates/github-actions-e2e.yml.template` 调整到 `.github/workflows/e2e.yml`。其他 CI 也要安装依赖和浏览器，提供 `E2E_BASE_URL` 与鉴权密钥，运行 `npm run test:e2e:ci`，并上传 HTML、JSON、JUnit 和 trace。正式 HTML 仍提升为命名快照，不把 runner current 目录当归档。

失败时先短循环：用 JSON reporter 运行，生成修复计划，把失败归类为选择器、超时、断言、鉴权、导航、接口、测试数据或未知，优先修最多的一类，重跑受影响 spec 或套件，再重新生成覆盖率。选择器失败先改 Page Object。超时等待用户可见就绪、接口响应或加载态消失。断言只检查稳定的用户可见结果。鉴权失败补充 storage state、测试登录或账号需求。接口或数据失败补充确定性 setup、route mock 或 cleanup。测试通过，或遇到必须由用户提供账号、环境、业务规则的明确阻塞时，停止修复循环。修复后的可见结果仍要打开真实画面复查裁切、断行和越界。

自检至少核对：每个发现的路由有加载或渲染测试，或有排除原因；主要动作、表单必填和成功路径、列表搜索重置分页空态、危险操作确认与取消、接口失败、重要跨页面流程、独立运行、选择器可维护性、setup 和 cleanup 都已覆盖或写明缺失原因。
