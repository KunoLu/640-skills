# R1 本地 API 包：安装与使用

`sbtd-runtime/` 是 v2.1.0-rc.1 起的「本地 API 包」：包含进程内 Python 库，`serve.py` 为其已路由的操作提供本地 HTTP 服务与 Dashboard；OpenAPI（`contracts/openapi.yaml`）中未标 `x-sbtd-implementation: library` 的操作已有 `serve.py` HTTP 路由或仍是 R2 契约，并非全部已实现。本文覆盖 §20.1「安装／使用文档」要求的可选启用、项目授权、观察关闭、升级注意、卸载与数据保留。宿主适配器的来源映射与 smoke 判定见 [host-adapters.md](host-adapters.md)。

## 导入（安装）

本包不进 PyPI，也没有打包发布流程。从仓库根通过 `PYTHONPATH` 导入：

```bash
cd /workspace/640-skills
PYTHONPATH=sbtd-runtime python3 - <<'PY'
from facade import RuntimeFacade
from event_store import EventStore
from stats_query import normalize_scope, query, serve_catalog
from report_snapshot import SnapshotStore
from csv_export import serialize_csv
from history_read import list_events, task_history
PY
```

依赖：Python 3.11+（`zoneinfo`）、`tzdata==2026.5`（无系统 IANA 时区数据库时的后备，含 Windows；已固定于 `requirements-serve.txt`）、PyYAML（仅测试与契约读取需要）。

## 运行时家目录（SBTD_RUNTIME_HOME）

所有审计与注册数据都在一个显式的运行时家目录下（PRD §10.1）。它独立于任何项目的 `.sbtd/`，不覆盖已有 HOME 资产。当前实现的布局：

```text
$SBTD_RUNTIME_HOME/
  config.json      # 观察开关（schema_version 1）
  registry.json    # facade 显式注册的项目（用户私有）
  audit.db         # SQLite/WAL：原始观察事件（观察开启且确认后才创建）
  spool/           # 待入库批次（随 audit.db 一起创建）
  snapshots/       # R2.0c：临时 ReportSnapshot，24h 默认 TTL，0700/0600
  exports/         # ready 产物及 manifest，ready 后 24h；与 snapshots/ 共享配额
```

`backups/`、`projections.db` 目前不创建。`snapshots/` 由显式 `serve` 或 `SnapshotStore(home)` 创建，`exports/` 由 `ExportStore` 创建，均不依赖观察开关。

## 可选启用与项目授权

观察默认关闭。开启与注册都是显式动作：

```bash
# 1. 建立家目录并打开观察开关
export SBTD_RUNTIME_HOME="$HOME/.sbtd-runtime"
python3 - <<'PY'
import json, os
from pathlib import Path
home = Path(os.environ["SBTD_RUNTIME_HOME"])
home.mkdir(mode=0o700, parents=True, exist_ok=True)
(home / "config.json").write_text(json.dumps({
    "schema_version": 1,
    "observation": {"enabled": True, "level": "metadata", "failure_policy": "best-effort"},
}) + "\n")
PY

# 2. 注册项目（显式授权）
PYTHONPATH=sbtd-runtime python3 - <<'PY'
import os
from pathlib import Path
from facade import RuntimeFacade
facade = RuntimeFacade(Path(os.environ["SBTD_RUNTIME_HOME"]))
print(facade.register_project(project_root=Path("/path/to/project")))
PY
```

边界（每条都有测试）：

- 未注册根、注册根的相邻目录、含 symlink 的根或 runtime home：拒绝，不读不写。
- 观察开关关闭或 config 不可读：`EventStore.open` 抛 `StoreError`，不创建 `audit.db`／`spool`；facade 写操作的业务副作用与旧 helper 一致、审计面为零。
- `EventStore.open(confirmed=False)` 拒绝；`read_only=True` 且库不存在时报错而不是建空库。只读调用（list／inspect／preview）不落任何文件。
- `installation_id`／`device_id` 由调用方显式传入（opaque 随机标识）；适配器在缺失时拒绝，不伪造（见 host-adapters.md）。

## 观察关闭

把 config.json 的 `observation.enabled` 置为 `false`（或删除该文件）即完全关闭：事件库拒绝打开，适配器报错退出，原工作流（task.md 状态机、路由、handoff）不受影响，也不产生任何审计文件。旧 helper 的直接导入不需要注册（R1.1 兼容层语义）。

## 升级注意

- 版本针：事件 `schema_version` 1.0、QueryScope `schema_version` "1.0"、CSV `export_schema_version` 1.1。三者独立演进；未知未来版本被如实拒绝（事件入库 `schema-rejected`、QueryScope 抛 `QueryScopeError`），不静默降级解释。
- CSV 从 1.0 到 1.1 的变化仅是末尾追加 `reasoning_tokens` 列；既有列顺序不变。消费方按列名读取则不受升级影响。
- 损坏的 `audit.db` 被拒绝且不替换为空库；不要手工删库后声称统计完整（§10.4）。升级前的数据库备份与版本化 migration 属于未来工作，本期没有自动升级流程。

## 卸载与数据保留

卸载即删除 `$SBTD_RUNTIME_HOME` 整个目录；包本身只是仓库内的源码目录，没有全局安装、没有 HOME／hooks／MCP 改动。删除前注意：

- `audit.db` 是原始审计事件的唯一副本；删除后历史统计不可重建。`registry.json` 是注册映射的唯一副本。
- 源 `task.md`／测试报告／handoff 永远不在该目录内，统计清理永不触及它们（§10.4）。
- ReportSnapshot 保存在 `snapshots/`，退出服务不删除；默认创建后 24 小时过期，下次启动清扫无引用过期快照。整个家目录的卸载删除是用户操作，不等于快照自动清扫授权。

## 快照与保留（R2.0c）

`SnapshotStore(home)` 要求显式 runtime home，默认 TTL 为 **86400 秒（24 小时）**。创建／复用返回 `expires_at`，`statistics/query`、`timeseries` 与快照 public view 均可获得该有效期；重启不续期，TTL 内凭原 `snapshot_id` 读取相同快照及 dataset。serve 使用 `--home` / `SBTD_RUNTIME_HOME` / `~/.sbtd-runtime` 的既有选址规则。

文件格式 **v1 + SHA-256**，见 [ADR 0003](../../docs/adr/0003-v2.1.0-rc.2-r2.0c-snapshot-persistence.md)。同目录临时文件完整写入、fsync 后原子 rename，POSIX 同步目录；半写、缺 checksum、错误版本、checksum 不符均拒读。损坏或未来格式文件保留，不替换 audit.db、不冒充空数据；重新查询生成新 ID。遗留 `.snapshot-*.tmp` 不会被当作快照。SHA-256 是损坏检测，不是防同机管理员篡改证明。

**清理授权独立依据 PRD §10.4 与 D13，不由 AC-61 覆盖。** 启动及每次新建前，共享协调器先清扫已验证的无引用过期 ready 导出对，再清扫无 pin 的过期快照与已确认残留 temp；各 Store 的显式 `sweep()` 仍只清扫其自有成品。不递归、不跟随 symlink/junction、不碰审计库、配置、spool、备份、源 task.md／报告／handoff。未知或损坏成品保留；运行期不明归属 temp 保留。没有定时器；当前实例已知过期 ID 返回 gone，删除后重启可能返回 not found，无永久 tombstone。

**R2.1a pin 对接：** 前端 `PinRegistry` 只固定 snapshot_id；它本身不是后端保活。HTML／CSV 作业接受前调用共享 `store.pin(snapshot_id)`，完成／取消／失败的 `finally` 调用 `store.release(snapshot_id)`；引用计数未归零时，即使到期，get/dataset_page 仍可读且 snapshot sweep 不删除。R2.1a 不恢复进程中断的在途作业；重启只装载已完整发布并通过校验的 ready 产物，因此无需恢复在途 pin。

目录／文件沿用 POSIX 0700／0600，Windows ACL 尚未本机验证。单 runtime writer 由 serve 实例锁保证；库调用者须保证同一 home 的独占管理，并将同一个 SnapshotStore 传入 ExportStore。当前仍启动装载全部快照，无内存淘汰策略。查询审计事件（`query.executed`）当前也不落盘。回滚到 R1 内存实现不会自动删除新文件，但不能解析它们；可重新查询，原始事件不受影响。

### 共享磁盘配额（R2.2 PR-1）

`snapshots/` 与 `exports/` 共用 **2,000,000,000 字节（2 GB，非 2 GiB）**。可在启动前设置 `SBTD_RUNTIME_DISK_QUOTA_BYTES`；只接受 ASCII `[0-9]+` 正整数，允许前导零，不接受空白、符号、单位、小数、指数或零。非法值明确拒绝启动，不回显原值；启动只解析一次，不热更新。

清扫后按两目录直接子项的普通文件 `st_size` 合计 U；manifest、坏文件、孤立文件与在途 temp 均计入，hardlink 的每个普通文件目录项各计其 `st_size`；symlink／junction、其他非普通项和嵌套目录内容不计入。U 达到 L 的 80% 仅记服务端日志，无新增 `meta.warnings`。U > L 时拒绝新建；U == L 允许。本规则不预留未来产物大小，已受理作业可能暂时使占用越限，不因此删除未过期数据。坏／未知文件持续占用时，应人工确认归属或调整上限，不自动清空。

新导出或 `POST /api/v1/statistics/query` 所需的新快照被拒绝时返回 HTTP **507**，body 恰为 `{"detail":"DISK_QUOTA_EXCEEDED","used_bytes":U,"quota_bytes":L}`（U／L 是异常携带的整数），无本次文件；导出还保证无 job、export_id。统计查询先校验 scope（非法时 400），仅新建快照进入共享配额准入；已有未过期匹配快照即使当前超限也复用并返回 200。快照库仍抛 `disk_quota.DiskQuotaExceeded`，属性 `used_bytes`／`quota_bytes` 相同；未新增独立的 snapshot 创建 HTTP handler。已有快照复用、幂等导出重放不新增文件。默认值容量实测校准留给 PR-4。

PR-4 提供可复跑的开发机基准（不进入默认 unittest discover）：在已具备本仓库 serve 依赖的 Python 环境运行 `python3 -B sbtd-runtime/tests/runtime_perf.py --events 1000000 --samples 3 --seed-seconds 900 --output ai/tasks/v2.1.0-rc.2-r2.2-e2e-security/reports`。它仅创建隔离的合成 runtime home，通过完整 `EventStore.append` 路径写入；达到生成时限后报告实际规模，不外推为百万事件。可分别用 `--events 1000`、`--events 10000` 比较容量增长。报告保存原生 JSON、同 stem 中文摘要、可用格式样本及 public snapshot manifest；默认删除本次合成 home，`--keep-home` 可供后续浏览器实测，不能指向真实账号数据。

热查询重复相同 scope；冷查询用不同结束时间微秒确保没有匹配快照，不清空 OS 缓存、不计服务启动。导出测量真实 serve 的 POST 至 ready，含排队／JPEG preflight／轮询，不含下载。已有合规 renderer 时可加 `--renderer-home <已有 runtime home>`，只复制其 `browsers/`，不复制 profile、不安装依赖；不可用时记录原因与真实 503，不用替身。Python Playwright 与 pinned shell 可用时同时测首次显示 13 个 Panel 和报告几何；平台／字体人工视觉仍独立验收。

审计路径目前为全量 replay／排序后分页；CSV 生成目前完整缓冲，客户端分块下载不代表流式生成。报告区分当前规模耗时、索引／流式要求与百万规模覆盖；小规模 met 不代表 AC-62 通过。容量校准与 D9 证据边界记录在 `ai/tasks/v2.1.0-rc.2-r2.2-e2e-security/task.md` 的 PR-4 追加节，默认配额数值未改。

PR-4 容量实测结论（developer-local Linux，非参考机／Mac 证据）：1,000／10,000／11,500 事件的「一个快照＋HTML＋CSV（含 manifest）」分别占 2,579,665／25,507,472／29,329,547 字节。保持默认 **2,000,000,000**，不改代码；最大已测档按 24h 内 24 个不同快照＋4 组 HTML/CSV 估算为 584,539,788 字节，低于 80% 预警点 1,600,000,000。JPEG/PDF 在本机生产 renderer 不可用，完整四格式一套占用与完整套数仍未测，不能把缺失字节当 0；Mac 字节数与人工视觉／字体确认仍 pending。生成时限只在批次间检查，阻塞批次可能超时，不是硬 deadline。公式、各格式原始字节、临时峰值下界与完整限制见上述 task 的「PR-4 容量校准」节。

## R1 没有的东西（如实声明）

- 没有 HTTP 服务与 Dashboard（R2。R2.0a PR-2 起见下文「R2.0a：serve」）。
- R1 没有 `/api/v1/exports*` 导出作业；R2.1a 起支持 HTML／CSV，见下文。库面仍可通过 `csv_export.serialize_csv(snapshot)` 直接获得 CSV 字节。
- R1 没有 JPEG／PDF／HTML 导出和落盘快照保留；R2.0c 起快照保留已实现，R2.1a 增加 HTML／CSV 作业，R2.1b 增加 JPEG／PDF（#153 合并后 HTTP 已开放）；仍没有远程业务控制端点。
- rc.3 门禁为 `codex@0.177.4` + `omp@19.6.1`，均于 2026-12-15 通过[基础只读隔离冒烟](host-adapters.md#当前固定版本的隔离-smoke)及入库、重导、重放和精确分类。状态以 `contracts/capability-matrix.json` 为准；两宿主均须通过，旧 R1 单宿主兜底不适用。旧冒烟保留为历史，非门禁版本仍为 unsupported。基础 smoke 不代表完整审批／MCP／失败／中断验收或发布已通过，未知不能当作 PASS。

### R2.1a：离线 HTML／全量 CSV 导出

`POST /api/v1/exports` 必须提交
`application/json`，例如 `{"snapshot_id":"snap_0123456789abcdef0123456789abcdef","format":"html"}`。
`snapshot_id` 固定点击导出时已完成的快照；`format` 接受 `html`、`csv`、`jpeg` 或 `pdf`。
JPEG／PDF 需要下述可选 renderer；现有 Bearer、CSRF、Idempotency-Key 要求不变。
快照 ID 必须完整匹配 `^snap_[0-9a-f]{32}$`。

可省略 `presentation_state`（使用现有 ReportDocument 默认呈现状态）；若提供，
须包含与 Dashboard `PresentationState` 相同的七个字段：`theme`、
`report_width_px`、`expanded_detail_ids`、`table_sort`、`preview_row_sets`、
`panel_order`、`legend_state`，具体类型见 OpenAPI `ExportPresentationState`。
`report_width_px` 与 `preview_row_sets` 的值为非负 number，允许零与小数；不限制为 integer。
可选第八个字段 `locale` 决定导出产物的文案语言：`"en"` 或 `"zh"`；省略或取其他值时按 `"zh"` 渲染（向后兼容，中文产物逐字节不变）。`locale` 只影响 HTML 文案与 Panel 标题（`title_en`／`title_zh`），不改变 CSV 数据范围。
`panel_order` 必须是 `sbtd-runtime/contracts/panel-manifest.json` 中所有 Panel ID
的完整、唯一排列，可调整顺序；空列表、重复、未知或遗漏 ID 均要求 400 BadRequest。
schema 检查非空与唯一性；成员资格和完整性由服务按 manifest 校验，不在 schema 复制枚举。
请求和呈现对象拒绝未知字段；排序、预览行数和隐藏图例不改变 CSV 全量数据范围。
createExport 对非法／缺失请求（包括 snapshot_id 不满足 pattern）返回 400 BadRequest；
格式正确但不存在／不可见的快照为 404，已过期快照为 410；不能静默替换成新快照。
这与既有快照 PATH 参数不同：PATH ID 格式错误在 runtime 中按不存在处理，返回 404。

接受成功返回 **202**，标准 Envelope 的 `data` 恰为 `{"export_id":"exp_…"}`；不表示文件已生成。使用同一请求与 Idempotency-Key 重试获得同一 ID，换请求而复用该键返回 400。`GET /api/v1/exports/{export_id}` 查询 queued／generating／ready／failed／cancelled；ready 后 `GET /api/v1/exports/{export_id}/file` 下载一个文件。`DELETE /api/v1/exports/{export_id}`（Bearer、CSRF、Idempotency-Key）取消／清理本作业。下载不接受 query 参数或文件路径；无 session、非法路径、其他 runtime home 的 ID 被拒绝。

授权沿用现有本地服务：配对 session 可读取当前 runtime home 的快照与导出，不新增多用户／租户隔离。serve 重启使旧 session 失效；重新配对后可按原 export_id 下载该 home 内仍有效的 ready 文件。任何下载都不重新查询实时数据，字节与 SHA-256 保持不变，下载或重启不续期。

- **HTML**：单文件静态正文、内联 CSS／SVG，无外部脚本、CDN、字体或 API；所有 Panel 的身份／指标绑定来自 manifest。系统字体栈含 PingFang SC、Hiragino Sans GB、Microsoft YaHei、Noto Sans CJK SC／JP；不写入机器字体路径。深浅主题、顺序、宽度、排序、预览行数、展开详情和隐藏系列说明随请求固定；HTML 预览不等于完整审计明细。
- **CSV**：沿 snapshot-bound dataset cursor 取完所有授权数据族，复用 schema **1.1** serializer；BOM、固定列、空值与公式转义不变，不受 HTML 预览／排序／图例限制。
- **输出安全**：四格式均在后端输出层应用统一脱敏；manifest 记录 `redaction_policy_version`。不输出原始对话 JSON、秘密或绝对路径；HTML 文本转义，CSV 保留文本公式防护。task 行始终导出，聚合值（指标）按全部事件计算，被屏蔽的事件仍计入聚合值；run、step 及其他派生行按 `fields.event_id` 跟随其依据事件，依据事件被屏蔽时一并不导出；`privacy.exportable` 为 false 或 `privacy.classification` 不是 `local-metadata`（缺省分别视为 true 与 `local-metadata`）的事件不进入导出明细，`privacy` 缺失或非对象时不据此屏蔽；元数据行保留，`rows:<family>` 计数按实际导出行重算，有明细行被屏蔽时追加 `WITHHELD_NON_EXPORTABLE:<n>` 警告，n 为被屏蔽的明细行数，HTML／JPEG／PDF／CSV 均采用上述口径；不在脱敏前改写指标输入。JPEG／PDF 消费同一已过滤 HTML。
- **产物与保留**：`$SBTD_RUNTIME_HOME/exports/`，目录 0700、文件 0600（POSIX）。artifact 与 v1 JSON manifest 依次用同目录 temp、fsync、atomic rename 发布；manifest 为 ready 标记。记录 MIME、字节数、SHA-256、固定范围、Panel、数据族行数、renderer／脱敏版本和告警。半成品、坏摘要与未知版本不提供下载；失败只报告安全错误，不泄露本地路径。
- **清扫**：ready 起默认 **86400 秒（24h）**；启动、新建前及显式 `ExportStore.sweep()` 清扫，没有后台定时器。仅删除已验证且无引用的过期 artifact／manifest 对；共享启动／准入清扫还调用快照所有者及残留 temp 清理，见上方配额说明。未知、损坏和不明归属文件保留，不升级半成品；不触及 audit.db／配置／源 task／报告／handoff／浏览器下载文件。删除后本进程记 gone，重启后可返回 not found。

一个本地 worker 串行生成；取消由作业在取数／发布边界响应，不影响其他业务测试或 Agent。manifest 摘要用于损坏检测，不抵御同机管理员篡改。共享磁盘配额见上方 R2.2 PR-1；Windows ACL、macOS／Windows 视觉及四格式对账仍待 R2.2 后续 PR。撤回代码不迁移或删除原始事件／快照；已下载文件不由服务回收。

### R2.1b：可选 JPEG／PDF renderer（HTTP 与库级）

不改变业务项目依赖或 lockfile。先取得安装授权，再在扩展专用虚拟环境中安装；不自动下载、不回退到用户 Chrome/profile：

```bash
python3 -m venv /path/to/sbtd-renderer-venv
/path/to/sbtd-renderer-venv/bin/python -m pip install \
  -r sbtd-runtime/requirements-serve.txt \
  -r sbtd-runtime/requirements-renderer.txt
export SBTD_RUNTIME_HOME=/path/to/sbtd-runtime-home
PLAYWRIGHT_BROWSERS_PATH="$SBTD_RUNTIME_HOME/browsers" \
  /path/to/sbtd-renderer-venv/bin/python -m playwright install --only-shell chromium
```

Playwright 精确固定 **1.64.0**，Chromium headless shell **156.0.8078.4 / revision 1248** 随包固定。Linux 字体依赖见 [`renderer-system-dependencies.txt`](../renderer-system-dependencies.txt)：`fonts-noto-cjk=1:20240730+repack1-1`（本次 Debian 环境实际已安装）。如发行版提供该版本，可在独立授权后使用 `sudo apt-get install 'fonts-noto-cjk=1:20240730+repack1-1'`；不要把别的版本静默当成已验收环境。字体不入仓。可用 `fc-match 'Noto Sans CJK SC'` 和 `fc-match 'Noto Sans CJK JP'` 核验字体选择；macOS／Windows 字体与视觉证据仍属 R2.2。

本次 Linux x64 `--only-shell` 实测：下载 shell 约 **120 MiB**、FFmpeg 约 **2.2 MiB**；解压后整个 `browsers/` apparent size **290,381,668 bytes（约 277 MiB）**，实际分配 **291,356,672 bytes（约 278 MiB）**。不含 Python venv、字体及导出产物；不是所有平台的通用占用值。安装和版本升级都应重新确认磁盘与依赖。

库级调用（`snapshot` 来自当前 `SnapshotStore`，不接受 URL／HTML）：

```python
import time

from export_render import ExportRenderer, default_presentation
from export_store import ExportStore

exports = ExportStore(home, snapshots, ExportRenderer(snapshots, home=home))
try:
    export_id = exports.create(snapshot.snapshot_id, "pdf", default_presentation())
    while (info := exports.get(export_id))["status"] not in {
        "ready", "failed", "cancelled"
    }:
        time.sleep(0.1)
    if info["status"] != "ready":
        raise RuntimeError(info["error"] or info["status"])
    payload, metadata = exports.download(export_id)
finally:
    exports.close()  # 关闭会取消尚未完成的作业；不要在轮询完成前退出。
```

`GET /api/v1/capabilities` 的 `data.exports` 分格式提供 `available`、`reason` 与 `http_available`。Playwright、专用 browser 或必需 CJK 字体缺失时，仅 JPEG／PDF 不可用且附原因；HTML／CSV 不受影响。JPEG／PDF 的 `http_available` 与 renderer 的 `available` 一致：依赖可用时为 true，否则 false。依赖可用不保证每次作业成功。

JPEG 使用当前主题、1440 CSS px、默认 2x、质量 90、完整长图与不透明背景；等待字体和布局，禁动画。`browser_renderer.MAX_SIDE_PX=32000` 与 `MAX_PIXELS=80000000` 是模块级可配置建议值（实测后冻结），须在提交作业前设置，独立 worker 沿用该次配置。2x 超限仅在完整内容和不低于 1440 CSS px 宽度下回退 1x；截图前在调用进程发出 `RuntimeWarning`（精确字符串 `EXPORT_SCALE_DOWNGRADED:1x`），告警处理返回后才截图，manifest 保留同一字符串。调用方可用 Python `warnings` 机制提前显示／捕获通知；ExportStore 调用发生在其工作线程，应在提交作业前配置告警处理，不应在处理器中阻塞。1x 仍超限抛库级 `RendererError.code=EXPORT_IMAGE_SIZE_LIMIT`，异常的 `max_edge_px`／`max_total_pixels` 是 worker 当次生效的配置值，不截断、不分包、不发布半成品。PDF 为 A3 横向、10mm 边距、保留背景的可搜索文字／矢量文档；长表分页重复表头，9pt 页脚含标题、范围、短 snapshot ID 与页码。
上述 `RuntimeWarning` 是直接库级生成路径的通知机制；HTTP 预检已决定的降级通过下述 202 `meta.warnings` 通知，作业不再另作比例决定。

HTTP 已按合并的 [contract PR #153](https://github.com/KunoLu/640-skills/pull/153) 开放，并接线 [#154](https://github.com/KunoLu/640-skills/pull/154) 的失败状态及 [#159](https://github.com/KunoLu/640-skills/pull/159) 的重放优先级：先完成访问检查（401／403）及识别重放所需的 400 校验（JSON content type、必需 Idempotency-Key、合法 CreateExportRequest），再查询幂等重放；仅新 JPEG／PDF 请求继续使用与 capabilities 相同的可用性检查。仅依赖可用时，新 JPEG 请求在返回 202 之前，于线程池内调用 `BrowserRenderer.preflight()`，沿用单作业信号量与隔离浏览器；期间固定 snapshot 引用、呈现状态、同一已过滤／脱敏静态 HTML 和当次 caps。2x 安全则正常受理；仅 1x 安全时，202 Envelope 的 `meta.warnings` 包含精确字符串 `EXPORT_SCALE_DOWNGRADED:1x`（保留其他报告告警），`data` 仍恰为 `{"export_id":"exp_…"}`。作业沿用预检选定比例，不另行静默降级；生成时复测若该比例不安全则失败且不发布。PDF 为多页输出，无图像尺寸预检，新请求在依赖可用时返回 202 后生成。下载 MIME 分别为 `image/jpeg`、`application/pdf`，get／download／delete 路由不变。
保留期内的同 canonical payload／同 Idempotency-Key 重放（包括重启后重新配对）立即返回原 202、原导出 ID 与原 `meta.warnings`，即使 renderer 依赖已不可用、快照已不存在或过期、共享配额超限、JPEG 现在会超限，也不重新检查能力、不重复预检或 pin、不创建新作业／ID／文件。同 key 不同 payload 仍返回 400。仅新请求继续按适用的 503 → 404 → 410 → 507 → 422 顺序准入；507 `DISK_QUOTA_EXCEEDED` 现由共享配额执行。已接受作业的 GET／download 不受 createExport admission 检查影响。导出自身过期并清扫后仍沿用既有 Store 行为：本进程返回旧 ID，GET／download 为 410；已清理的告警 metadata 不额外保留，不重新生成导出。

当前已路由 HTTP handler 的通用错误仍为单键 JSON `{"detail":"错误说明"}`，不包 Envelope；OpenAPI 的 `DetailError` 用必需字符串 `detail` 描述 400／401／403／404／410 与下载 409，不枚举动态说明。422／503／507 保留各自独立错误体，不能把带数值字段的 422／507 当成单键通用错误。补齐 schema 不代表 refresh、ingest 或 getOpenApi 等尚未路由的操作已可调用。

下载 `GET /api/v1/exports/{export_id}/file` 的 **409 ExportNotReady** 表示导出作业存在但不是 ready：queued／generating／failed／cancelled 均不能下载，body 为 `{"detail":"export is not ready"}`。这是通过访问及参数检查、且未先触发 404／410 后的状态判断，不保证稍后重试一定成功；get／delete 导出不因此增加 409，其他操作的共享 Conflict 声明不变。

框架未匹配路由的 404、方法不允许的 405，以及通用 500 是 `text/plain`，不是上述 JSON 错误体。此边界依据读代码与最小内存探针，不是完整服务实测；未认证访问未知 `/api/` 路径可能先被中间件返回 JSON 401，不能把所有 404 都视为业务 `{"detail":"not found"}`。通用 500 正文为 `Internal Server Error`，不暴露异常细节。

JPEG 在 1x 仍超限时，createExport 返回 **422**，JSON body 不包 Envelope、不含额外字段：

```json
{"detail":"EXPORT_IMAGE_SIZE_LIMIT","max_edge_px":32000,"max_total_pixels":80000000}
```

上述数字仅示例；响应携带当次生效 caps，不是冻结常量。422 不创建作业或导出文件，不遗留 snapshot pin；可改用 PDF／HTML 或减少展示明细。库调用仍可独立调用 `BrowserRenderer(home, snapshots).preflight(snapshot, format, presentation_state, cancelled=None)`，返回 `{"scale": 2或1, "warnings": [...]}`（PDF 的 `scale=None`），不截图或创建作业；直接库调用方自行管理 snapshot 生命周期。

两项失败协议已由 **#154（`d46d4ad`）定义并实现**；2026-10-22 13:38 的合并前固定字符串规则已被取代：

1. **新 createExport 请求的 renderer 不可用**：仅非重放的 JPEG／PDF 请求同步返回 **503**，封闭 JSON body 精确为 `{"detail":"EXPORT_RENDERER_UNAVAILABLE"}`，不包 Envelope、不含 reason 或其他字段。依赖检查与 capabilities 共用同一检查／原因判定，在幂等重放查询之后、pin／JPEG 预检／建作业之前执行，因此被拒绝的新请求无 job、export_id、文件、snapshot pin 或 manifest。JPEG 不可用时不能执行尺寸预检，故新请求的 503 优先于尺寸 422；若依赖在检查后、预检期间消失，同样返回 503 并释放临时 pin。HTML／CSV 不执行该检查，也不返回此 503。其他非尺寸、非不可用的 JPEG 预检故障仍返回安全通用 500，无作业且释放 pin。
2. **202 后失败协议**：所有格式（包括 HTML／CSV）的 getExport 返回 200 Envelope，`data.status=failed`；renderer timeout 的 `data.error="EXPORT_RENDER_TIMEOUT"`，崩溃、受理后 renderer 不可用、作业时尺寸超限、发布失败及普通异常均为 `"EXPORT_RENDER_FAILED"`。queued／generating／ready／cancelled 的 `error` 必须为 `null`，已发布 manifest 同样如此。内部诊断仅以安全错误码写服务端 warning，不记录异常原文、stderr、traceback、路径或凭据，不塞入其他 API 字段。download 保持 409 `{"detail":"export is not ready"}`；失败不发布 artifact／manifest，不伪造 ready。#153 的受理前尺寸 422 与 202 降级 warning 不变。

每作业独立子进程与临时 profile，不复用浏览器登录态；只允许内存报告主文档，其他路由一律 abort，禁止外联和任意 file 读取。进程内单作业信号量限制 JPEG／PDF 并发，配合服务现有单 runtime writer 锁；取消／超时终止本作业并清理 profile。作业复用现有 pin、`exports/` 原子发布、manifest／SHA-256、ready 后 24h 保留和启动清扫，没有第二条存储路径或新增配额策略。

隔离是应用级边界，Chromium 显式使用 `chromium_sandbox=False`，不声称 OS sandbox 或浏览器漏洞防护。POSIX 在回收 worker PID 前终止其独占进程组；Windows 使用 kill-on-close Job Object 保有后代进程所有权，即使 worker 先退出也能终止后代。Windows 原生 crash 回归已入仓，但本次 Linux 环境跳过；平台实测属 R2.2。整个库级作业默认 60 秒预算，包含依赖预检、HTML 生成、信号量等待和渲染；取消、超时及失败不会发布半成品。

macOS Python 3.11／3.12 缺少 `os.waitid`，renderer 使用 `kqueue` 观察退出但不提前回收 leader；终止独占进程组后才回收并检查真实退出码。Linux 的 `waitid(WNOWAIT)` 与 Windows Job Object 隔离保持不变。

## R2.0a：serve（本地 Dashboard 服务，D5–D8）

R2.0a PR-2 起仓内有 HTTP 服务层 `sbtd-runtime/serve.py`（Starlette＋uvicorn，ADR 0001 §2），服务入仓的 `dashboard/static/` 产物并接 R1 真实库面（`stats_query`／`report_snapshot` over `EventStore`）。安装精确钉版依赖后从仓库根启动：

```bash
python3 -m pip install -r sbtd-runtime/requirements-serve.txt
PYTHONPATH=sbtd-runtime python3 -m serve [--port 6400] [--no-open] [--home PATH]
```

行为（访问控制见 `tests/test_serve.py` 的真实进程／socket 测试，落盘见 `tests/test_snapshot_persistence.py` 与 R2.0c task 的真实重启 smoke）：

- 只绑定 127.0.0.1；Host 白名单 localhost／127.0.0.1／[::1] 且端口相等，Origin 全匹配，规则硬编码无配置面（D8）。
- 端口占用即启动失败、退出码非零并提示 `--port`（D5）；重复启动经 `serve.lock` 实例锁＋端口双判报「已有实例」，陈旧锁（死 pid／不可读／损坏）按无效处理（D6）。
- 前台运行，Ctrl-C 干净退出并移除锁（D6）。
- 一次性 ticket 只经自动打开浏览器的 URL fragment 交付（默认 `--open`）；`--no-open` 或打开失败时写入 `$SBTD_RUNTIME_HOME/pairing-ticket`（0600）由用户手动配对。ticket 短时（300s）一次性、读后即毁、终端与日志不打印（D7；命令行参数可见风险与残余风险见 ADR 0002 §3）。配对换取 session Bearer＋CSRF（`X-CSRF-Token` 响应头），unsafe 方法要求两者。
- 审计库不可用（观察关闭／无 audit.db）时服务仍启动，查询响应 Envelope meta 带 `AUDIT_STORE_UNAVAILABLE:*` warning 且 complete=false，不编造数字。
- R2.0c 起快照落盘 `snapshots/`，默认 TTL 24h，创建告知 expires_at；TTL 内重启仍可读取；R2.2 PR-1 起按共享配额规则执行启动及新建前清扫。

跨平台（macOS／Windows）证据与 Host/Origin 负例对账属 R2.2；Windows 上实例锁的活 pid 判定（`os.kill(pid, 0)` 语义）未在本期验证。

### R2.2：原生 E2E 与对账

CI 新增 `runtime-e2e-macos`／`runtime-e2e-windows`：真实 serve 子进程、`--no-open` 文件配对、API、同快照四格式下载、字体及 Panel／关键值对账。Windows 自动化使用独立 console process group 的 CTRL_BREAK；serve 将 SIGBREAK 按 Ctrl-C 清理，释放实例锁。POSIX 仍用 SIGINT。

安装上述 serve／renderer 精确版本后，可在仓库根运行：

```sh
python3 -B sbtd-runtime/tests/runtime_e2e.py --install-browser --output /path/to/evidence
```

`--install-browser` 仅授权向本轮隔离临时 home 安装 pinned Chromium `--only-shell`，退出后删除该临时 home；不碰已有用户 runtime。JSON／同 stem 中文 Markdown 逐格式记录结果和来源。renderer 不可用时 HTML／CSV 仍须成功，JPEG／PDF 明确为 unavailable，不是四格式通过；可用时渲染失败使命令失败。PDF 使用已有 `pdftotext`，缺工具时只对账 renderer 输入；JPEG 不做 OCR。Windows chmod 不等于 POSIX 0600／NTFS ACL 证明。CI 平台报告不替代 D9 用户 Mac 视觉／字体确认或 §18 性能验收。

`--install-browser` 模式下，下载／安装命令失败会使 E2E 失败，不能冒充平台 unavailable；只有安装完成后的真实 capability 检查可记录不支持原因。

无论成功或失败，JSON 保存脱敏后的 serve stdout／stderr 与 runtime home 日志；每段最多 16384 字符，home 日志合计最多 65536 字符／32 个文件。非预期 HTTP 状态另保存最多 4096 字符的响应正文；ticket、Bearer session、CSRF 值在截断和落盘前移除。原始服务日志泄漏凭据仍使 E2E 失败，不因证据脱敏而放行。

JPEG／PDF 的创建或生成失败时，原生 driver 另用同一快照下载的 HTML、同一 runtime home 重跑测试侧 worker 诊断。`renderer_diagnostics` 保存 worker 退出码、`error.json`／`result.json` 的存在状态与内容、stdout／stderr、包含被抑制 context 的异常链和出错位置；每个文本字段最多 16384 字符，先脱敏再截断。诊断沿用生产 job 写入、等待、进程组／Job Object 清理及结果检查，仅替换测试进程的输出捕获与异常记录，不改变服务端安全错误协议。诊断重跑成功也不改变原 E2E 的失败退出码。

PDF 抽取显式使用 `pdftotext -enc UTF-8 -layout`，二进制捕获后严格解码，避免 Windows 后台管道线程解码异常留下 `None`。工具缺失、无法执行、超时、非零退出、无输出、空文本或非 UTF-8 输出只记录 `source-document-only` 及原因，不声明 PDF 文本已验证；成功抽取的文本仍必须通过全部 Panel、CJK 和关键值断言。
