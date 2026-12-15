# T3.1：`sbtd-plugins` 下游迁移清单

**只读预验通过，迁移未执行。** 按 D4-A，此清单用于后续独立 `KunoLu/sbtd-plugins` 同步 PR。下游阻断项不阻断 `KunoLu/640-skills` v2.3.0 GA。

| 基线 | 只读定位 |
|---|---|
| `KunoLu/640-skills` | `main` `a3c8a06f3493e571c834bf8edc016eb8fe44a8a9`；历史稳定基准 `v2.2.0` / `170dc77a44b4064defbe1d220d65bec926960d26` |
| `KunoLu/sbtd-plugins` | `origin/main` `be099ddb5d0a8bb7e18fe736eb4c0f2eb6fa72ce`；`omp-sbtd-v0.2.0-rc.4`、`dsh-sbtd-v0.2.0-rc.4`。证据来自 Git 对象，不取本地滞后检出。 |
| 原生证据 / 中文汇总 | `$HOME/TEMP/v2.3.0-rc3-t32-multirepo/t31-downstream/t31-downstream-audit.{txt,md}`；`0600`，UTF-8／LF，仅本地留存，哈希见[任务卡](task.md#私有配对证据)。 |

## `omp-sbtd`：六项核查与迁移动作

下列相对路径默认以 `packages/omp-sbtd/` 为根；跨包文件用仓根路径标明。先处理四个阻断点，再更新投影、产物和验证证据。不要在 T3.1 所用基线或真实宿主上执行同步。

1. **锁定上游与分发范围。** `upstream/upstream.lock.json` 才是真实锁文件，不在仓根。现为 `schemaVersion: 1`、`transformVersion: p0-v4`，`resolvedRevision` 仍指 `v2.2.0`。在下游 PR 中解析实际获准同步的上游提交并锁其完整 SHA，不把预验 SHA 当未来发布 SHA。更新 `upstream/omp-distribution-map.yaml`：去掉 `ui-ux-pro-max`、仅随它存在的 Phosphor 资产、`ponytail`、`ponytail-review`、`ponytail-debt`；保留 `ponytail-audit` 与 `ponytail-LICENSE`。准入 `impeccable`、`shadcn` 和 `onboard/runtime/templates/skills/home/` 的获准载荷，纳入脚本、参考与模板及相应许可证／NOTICE。方案 1A 继续用原生 `/skill:home <args>`；不分发 `templates/commands/omp/home.md`，不注册 `omp-command` 实例。将 `upstream/omp-overlays/onboard/runtime/catalog.schema.json` 与 `catalog.json` 对齐上游 `schemaVersion: 2`（上游基线 20 条）；允许 `manualOnly`、`installScope` 与预留 `omp-command` 角色。核验输出无包装器，原生显式调用保留参数。
2. **切换 UI 探测，清理当前引用。** 更新 `packages/omp-sbtd/src/kit/index.ts:172` 的文件探测为 `impeccable/SKILL.md`；同时更新新发现的 `packages/omp-sbtd/src/extension.ts:174`，将 `optionalCapabilitySkills` 的 `ui: ["ui-ux-pro-max"]` 切为 `ui: ["impeccable"]`，另评估 `shadcn` 是否需要加入探测。保留 `ui` 能力 ID。核对 overlays、分发映射、`staged-old-legal-profile.ts`、`reviewed-r1-release-profile.ts`、`release-validator.ts` 与对应 kit／投影／发布／tarball／许可断言及 BDD 示例中的现行 `ui-ux-pro-max`、`ponytail`、`caveman` 引用。历史 CHANGELOG 与合法的 `ponytail-audit` 上游仓名不清除。
3. **保留标题映射，刷新规则文本。** `agents-section-map.yaml` 与两份上游 `AGENTS.*.md` 的 H1/H2 逐字逐序对齐，11/11（全局 6、项目 5），无缺项或多项。当前 `upstream/omp-overlays/AGENTS.global.md`、`AGENTS.project-root.md` 正文仍有 v2.2.0 残留。以最终锁定 SHA 刷新正文后重验 11 项映射和 6.5 KB 限制，单独核对本地 overlay 差异。
4. **刷新许可基线和 Kit Profile Catalog。** `scripts/p0/staged-old-legal-profile.ts` 从 `MIT` 扩展至 `Apache-2.0`／`MIT`，允许 `LICENSE.md`、`NOTICE.md` 等 `licenseFiles[].source`，校验并保留 `upstreamTreeSha256`、`overlayId`。同查 `reviewed-r1-release-profile.ts`、`release-validator.ts` 消费约束。刷新固定资产 ledger：`mattpocock-skills v1.3.2`、`ponytail-audit v5.3.3`、`impeccable-LICENSE`、`impeccable-NOTICE.md`、`shadcn-ui-LICENSE.md`、Home `LICENSE`／`NOTICE`，以及对应资产哈希、计数和 `stableNotice`。`kit/catalog.json` 是独立的 Profile Catalog：更新 `kitRevision` 为锁定 SHA，保留 `ui` 及现有可选能力契约，不与 Onboard 分发 catalog 的 v2 混用。重新生成 `kit/manifest.json`、projection report、NOTICE、SBOM 和 `upstream/generated`、`generated-omp`、`generated-agent-plugin` 的 manifests／产物，核对新账本和 tarball。
5. **落实投影隔离。** 在 `upstream/omp-distribution-map.yaml` 将所有 Codex 专属 `agents/openai.yaml` 显式置为 `policy: omit`，并从 Agent Plugin 对应复制集排除。不要假设文件名已被扫描器识别。单独审定第三方命中文档与脚本的准入；按下表完成扫描和 frontmatter 兼容回归，再验证两类输出。
6. **评估并验证 `omp@19.6.1`。** 按下表对齐开发依赖、运行时探针、发布门禁和账本，保留现有 peer 兼容范围，除非新必需行为有证据要求收紧。不得以本仓 `#248` 的宿主验收代证下游跨代兼容。

### 四项同步前置代码／Schema 阻断

| 阻断点 | 修正与通过条件 |
|---|---|
| 1. Stable manifest 严格 Schema | `upstream/src/omp-projection.ts:241–273` 的 `canonicalStableRepositorySchema`、`canonicalStableManifestSchema` 使用 `.strict()`。扩展它们和 `retainedProvenanceSchema`，按归属接收 `upstreamBaseTag`、`syncedAt`、`upstreamTreeSha256`、`overlayId`。用锁定上游真实 manifest 验证，未知字段仍拒绝，合法来源字段不丢失。 |
| 2. Phosphor 路径、许可及测试耦合 | `upstream/src/omp-projection.ts:33,788–842` 硬编码 `PHOSPHOR_METADATA_PATH`：`ui-ux-pro-max/data/phosphor-icons-upstream.json`。缺文件虽会走跳过分支，仍须移除该退役分支和其专属资产引用，更新 `test/staged-promotion-legal.test.ts:28`、`upstream/test/omp-projection.test.ts:30–32` 与 `THIRD_PARTY_NOTICES.md`。检查生成物无退役 Phosphor 资产、仍保留在用许可。 |
| 3. `/codex/i` 全字节扫描 | `upstream/src/omp-projection.ts:292–334,999–1060` 按全文件字节大小写不敏感扫描，不按 `agents/openai.yaml` 文件名隔离。既有映射中 12 个此类文件为 `include`，Agent Plugin 也曾复制 Web UI 对应文件。预验共 19 个命中文件：`impeccable/agents/openai.yaml`（含字面量 `Codex`）及该技能另 9 个文件、`shadcn/mcp.md`、`home` 3 份、`gherkin-bdd/references/sync.md`、`seo-geo` 2 份和 `web-ui-autotest-generator/README*.md` 2 份。落实所有 Codex 专属描述文件 `policy: omit`，两套产物都检查。第一方用合规 overlay 或审核现有内容绑定豁免；第三方禁止 `replace-with-overlay`，只能省略非必需项，或经独立审查升级 `transformVersion`，严格限定获准载荷。不得关闭全局扫描；验证保留的必需入口可用、未批准载荷仍触发 `PROJECTION_FORBIDDEN_TOKEN`。 |
| 4. Agent Plugin frontmatter 白名单 | `upstream/src/agent-plugin-projection.ts:200–207` 的 `SOURCE_FRONTMATTER_FIELDS` 缺 `disable-model-invocation`，在约第 619 行会拒绝带此字段的技能。对 `knowledge-base-integration`、`web-ui-autotest-generator`、`maestro-mobile-e2e`、`seo-geo` 及 `home` 明确投影响应，验证手动调用语义不丢失、不进入自动调用池，不能用任意字段放行代替契约。 |

### `omp@19.6.1` 跨代升钉评估

| 位置 | 下游当前状态 | 下游行动及验收 |
|---|---|---|
| `packages/omp-sbtd/package.json`、`pnpm-lock.yaml` | peer `>=19.1.0 <20`；开发依赖 `@oh-my-pi/pi-coding-agent` `19.1.0` | 升开发依赖为 `19.6.1` 并刷新锁；peer 已包含该版本，只有依赖新行为时才评估收紧。 |
| `packages/omp-sbtd/validation/p0/compatibility.v2.json` | `developmentRuntimeVersion: 19.1.0`、`peerRange: >=19.1.0 <20` | 开发运行时改 `19.6.1`；`peerRange` 与包清单同步。 |
| `.github/workflows/omp-runtime-linux-probe.yml` | `HOST_EVENT_TARGET_VERSION: 19.1.0`；Node 22、Bun 1.4.4 | 改为 `19.6.1` 并重跑 Linux 宿主事件探针。 |
| `.github/workflows/omp-section4-publish-gate.yml` | 约 L229／299／418 固定 `19.1.0`；Node 22、Bun 1.4.4 | 统一改为 `19.6.1`，重跑四命令面与离线 `npm ci` 门禁。 |
| `.github/workflows/omp-compatibility-certification.yml` 与 `validation/p0/compatibility-*.v1.json` | 受保护认证环境及 Status App 写账本 | 下游升钉发版后，在受保护环境补跑 `19.6.1` 三画像认证，用独立账本 PR 留证，不阻断 `640-skills` GA。 |

## `dsh-sbtd`：锁定手册同步

`packages/dsh-sbtd/scripts/sync-manuals.sh` 按 `MANIFEST.json` 白名单，从锁定 `sourceRevision` 读取 19 份手册与参考，核对 SHA-256。它不消费任何 `catalog.json`，不消费 OMP 包装器。下游 PR 用最终锁定 SHA 刷新 `sourceRevision` 和受影响摘要；在隔离工作树运行白名单同步，核对未变文件字节一致、无额外产物及重复同步无差异。下表仅对比稳定 `v2.2.0` 与预验 `a3c8a06f`；最终同步时按锁定 SHA 重算完整摘要。

路径记号：`stable/` = `sbtd-workflow-onboard/assets/external-skills/stable/skills/`；`bundled/` = `sbtd-workflow-onboard/templates/skills/`。

| 状态 | 上游源路径 | 行数 `+ / -` | SHA-256 前 12 位：稳定 → 预验 |
|---|---|---:|---|
| 变更 | `stable/domain-modeling/SKILL.md` | `+1 / -1` | `7b925d7b1e34` → `d0ad21ef16c6` |
| 变更 | `stable/grill-me/SKILL.md` | `+1 / -1` | `caaf8b8de168` → `23b80bb24750` |
| 变更 | `stable/grill-with-docs/SKILL.md` | `+2 / -2` | `7de372c13488` → `ba6ce7729112` |
| 变更 | `stable/grilling/SKILL.md` | `+2 / -2` | `a146842ed93c` → `f0596f6b01bf` |
| 变更 | `stable/to-spec/SKILL.md` | `+1 / -1` | `43ad9cf318e5` → `50abc36b9875` |
| 变更 | `stable/to-tickets/SKILL.md` | `+3 / -3` | `56ec23c5b278` → `6cd757365d61` |
| 变更 | `bundled/sbtd-task/references/methods.md` | `+4 / -4` | `a85ed03fb733` → `98c735a3ff92` |
| 变更 | `bundled/sbtd-task/references/presentation.md` | `+7 / -35` | `3a9be511b307` → `0969d5a2cac1` |
| 变更 | `bundled/sbtd-task/references/strict.md` | `+2 / -2` | `4e65ea7252d9` → `eecdc4b5032d` |
| 变更 | `bundled/sbtd-task/references/tooling.md` | `+1 / -1` | `3524ea4a381c` → `df19c49686a9` |
| 未变 | `bundled/book-ddd-distilled-modeling/SKILL.md` | `0 / 0` | `f63f424e1010` → `f63f424e1010` |
| 未变 | `bundled/book-ddia-data-design/SKILL.md` | `0 / 0` | `c5ef7682ef80` → `c5ef7682ef80` |
| 未变 | `bundled/book-legacy-change-safety/SKILL.md` | `0 / 0` | `b10f27a3b327` → `b10f27a3b327` |
| 未变 | `bundled/book-refactoring-pass/SKILL.md` | `0 / 0` | `bf220f8c8543` → `bf220f8c8543` |
| 未变 | `bundled/book-release-readiness/SKILL.md` | `0 / 0` | `359da496b438` → `359da496b438` |
| 未变 | `bundled/sbtd-task/SKILL.md` | `0 / 0` | `22f991e6fe23` → `22f991e6fe23` |
| 未变 | `bundled/sbtd-task/references/handoff.md` | `0 / 0` | `c0925015eb44` → `c0925015eb44` |
| 未变 | `bundled/sbtd-task/references/state.md` | `0 / 0` | `7a974f8e2411` → `7a974f8e2411` |
| 未变 | `bundled/sbtd-task/references/task-data.schema.json` | `0 / 0` | `fe7ef99baab8` → `fe7ef99baab8` |

## 下游 PR 提审条件

1. 记录最终上游 SHA 与下游基线；解决四项前置阻断，评审入包、排除和许可差异。
2. 在获准的下游隔离工作树运行 `kit-sync-upstream`、`kit-generate`、`write-sbom` 和 `sync-manuals.sh` 的适用流程。核对投影及发行产物可重现，许可与来源记录完整，手册白名单／完整摘要匹配。
3. 跑下游宿主探针、四命令面、离线发布门禁和相应契约检查。若投影、许可证、锁定 SHA 或消费接口有偏差，停止下游同步，不扩大扫描豁免；按原锁定 SHA 和成组产物回滚下游变更。
4. T3.1 未运行这些写入流程，未改下游或部署。不得以本清单或上游 CI 宣称下游同步／发布完成。

## 同步 PR 发版后的独立认证与账本步骤

下游同步 PR 合入并完成升钉发版后，在受保护环境执行 `19.6.1` 三画像认证，并通过独立账本 PR 留证。不把这两步当作同步 PR 提审或合入的前置门槛，也不以构建通过代证认证结果。
