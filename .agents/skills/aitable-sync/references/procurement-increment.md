# 采购增量识别：派发和跟踪

本场景是采购增量识别出的谈判候选物料，不是采购降本核算。

## 已有目标表

| 配置 | 当前值 |
|---|---|
| Base | 降本识别 |
| Base ID | `14lgGw3P8vvePdElTn1v0p3A85daZ90D` |
| 数据表 | 采购增量识别 |
| Table ID | `qzEedcw` |
| View ID | `N0XUl5q` |
| 地址 | `https://alidocs.dingtalk.com/i/nodes/14lgGw3P8vvePdElTn1v0p3A85daZ90D?iframeQuery=entrance%3Ddata%26sheetId%3DqzEedcw` |
| 主字段 | 业务结束月，文本 `YYYY-MM` |
| 去重定位 | 业务结束月＋物料编码 |

持续使用这一张表，通过业务结束月区分周期。目标配置保存在 `config/dingtalk_target.json`；该配置记载新增记录会触发通知施敏超，写入前核对实际自动化状态。

## 数据及字段

从 DuckDB `outputs.procurement_increment__detail` 导出，默认最新已归档月份的「优先谈判」物料。每条记录包含以下 18 个字段：

| 字段 | 内容 |
|---|---|
| 业务结束月 | 文本，`YYYY-MM` |
| 物料编码、物料名称、规格、主单位、五级分类 | 物料识别信息；目标表的物料编码为文本，写入前转换为文本 |
| 核心供应商名称 | 核心供应商名称 |
| 谈判优先级 | 优先谈判、观察或不建议 |
| 采购负责人 | 钉钉人员字段，按下方规则转换为真实用户 |
| 任务状态 | 新记录默认为「待处理」，后续由采购员维护 |
| 最近12个月采购净量 | 数字 |
| 最近12个月含税金额万、核心供应商含税金额万 | 数字，单位万元 |
| 采购量趋势指数、连续增长月数 | 数字 |
| 最近1个月环比增长率%、单一供应商供货占比%、最近3个月采购量占比% | 数字；导出时已将比例乘以 100 |

## 导出和负责人

```bash
uv run python scripts/export_dispatch_tasks.py
uv run python scripts/export_dispatch_tasks.py 2026-10
uv run python scripts/export_dispatch_tasks.py 2026-10 --priority all
```

输出 `outputs/dingtalk_dispatch_<YYYY-MM>.json`，包含 `records`、`rows`、`owner_summary`、`unmapped_categories` 和 `owner_user_ids`。**当前脚本在 `records[*].采购负责人` 中导出姓名，`owner_user_ids` 另提供姓名到 userId 的映射；姓名不是多维表人员字段的写入值。** 写入前按姓名查映射，取得真实 userId，再由钉钉执行环境按人员字段契约组装。缺少映射时停止该条写入并核对人员，不猜 ID 或静默写空。当前脚本不会自动完成这一转换或验证缺失映射。

| 负责人 | userId | 负责人 | userId |
|---|---|---|---|
| 袁冬月 | `yuandy1` | 徐丹 | `xudan6` |
| 程新定 | `chengxd1` | 李晓玉 | `lixy61` |
| 史迪威 | `shidw2` | 林飞燕 | `linfy1` |
| 王林霞 | `wanglx6` | 黄桃 | `huangtao7` |
| 施敏超 | `shimc2` | | |

脚本按五级分类识别负责人，未匹配分类兜底施敏超，并列在 `unmapped_categories`；这一兜底仅适用于采购增量，不适用于采购降本。指定月份未归档时先完成归档，不用入库流水替代归档结果。

## 推送

```bash
# 常规月度推送：按「业务结束月+物料编码」跳过表内本月已有记录
uv run python scripts/push_increment_aitable.py 2026-11

# 补推历史月份：物料在表内任意月份出现过就不再新建
uv run python scripts/push_increment_aitable.py 2026-09 --skip-existing-materials

# 大批量写入时临时关闭新增通知，写完自动恢复
uv run python scripts/push_increment_aitable.py 2026-09 --pause-flow G-FLOW-103C6B940374213ED4CB0007

uv run python scripts/push_increment_aitable.py 2026-09 --dry-run   # 只统计
```

- 写入按字段名取实际 fieldId，`任务状态`/`谈判优先级` 写选项名，`采购负责人` 写 `[{userId, corpId}]`；缺 userId 映射或选项名不在字段里直接停止，不写空值。
- 单批 100 条，带 client-token 并落账 `outputs/increment_push_ledger.json`；批次失败即停，不自动重放。
- 同月已有记录不更新、不覆盖采购员维护的任务状态；跨月去重只影响是否新建。
- 写后回读核对当月条数与金额，条数不足时以退出码 2 报错。
- `--pause-flow` 期间自动化停止触发，脚本在 `finally` 里恢复；中断后先确认 `workflow list` 状态再重跑。

## 拉取

派发后把表内当前状态读回本地，用于核对采购员维护的「任务状态」「采购负责人」，或给跟踪清单取数。只读，不写表。

```bash
# 全表拉取，落一个快照
uv run python scripts/pull_increment_aitable.py

# 只拉某个月
uv run python scripts/pull_increment_aitable.py --month 2026-10

# 同时导出 CSV，Excel 可直接打开
uv run python scripts/pull_increment_aitable.py --month 2026-10 --csv
```

| 输出 | 说明 |
|---|---|
| `outputs/increment_aitable_snapshot.json` | 全表快照；指定月份时改为 `outputs/increment_aitable_<YYYY-MM>.json` |
| 同目录 `.csv` | `--csv` 时生成，列与表字段一致 |

常见用法：派发后按 `--month` 拉当月快照，用「业务结束月＋物料编码」与 `outputs/dingtalk_dispatch_<YYYY-MM>.json` 对照，确认哪些记录的任务状态或负责人已被采购员更新。

快照内容：

- `source`：Base / 表 / 视图 ID；
- `synced_at`、`month_filter`、`count`；
- `summary`：按月份、任务状态、谈判优先级、负责人计数；
- `duplicates`：「业务结束月＋物料编码」重复组，正常应为空；
- `records`：18 个业务字段 + `记录ID` + `负责人userId`；负责人已解析为姓名，解析不到时保留 userId。

注意：

- 表内 singleSelect 返回 `{id,name}`、人员字段返回 `[{corpId,userId}]`；拉取按名称归一，不把选项 ID 写进快照。
- 快照是拉取时点的状态，重新拉取会覆盖同路径文件；需要留档时用 `--month` 或 `--out` 指定不同路径。
- 任务状态和负责人以多维表为准；本地派发 JSON 只代表派发时点，不要用旧文件覆盖新状态。
- 当前表没有独立「反馈」文本字段，谈判结论只体现在任务状态和负责人变更上；若后续新增字段，先更新本文档的字段表再改脚本。

## 同步和反馈

读取目标表实际字段 ID 和类型；新月份新增记录，同一月份按「业务结束月＋物料编码」定位已有记录。只更新系统生成字段，保留采购员维护的任务状态、反馈和负责人修正；不要用新记录默认的「待处理」覆盖已有记录。

写后核对月份、条数、负责人及金额。跟踪反馈通过拉取快照读取：`任务状态`、`采购负责人` 的变更以多维表为准；表内暂无独立反馈文本字段，如需记录谈判结论，先在表中加字段，再同步本文档的字段表和拉取脚本。
