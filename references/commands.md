# 命令手册

以下命令省略 `uv run --locked kettle-ops` 前缀。多项目使用 `--project erp`。全部命令接受 `--config /path/to/application.yaml`，也可设置 `KETTLE_CONFIG`。

| 操作 | 用法 |
|---|---|
| 列出项目、环境、方言 | `projects` |
| 检查 Python、项目目录和数据库连接 | `doctor` |
| 创建约束、索引 | `init` |
| 全量重建或增量维护项目快照 | `scan --project erp`、`update --project erp` |
| 查看快照、全部异常、未解析项 | `status`、`errors`、`unresolved` |
| 按名称查找 UID | `search order` |
| 展开任务的静态分支和转换连线 | `flow jobs/main.kjb` |
| 递归查询上级或下级 | `callers order.ktr`、`dependencies main.kjb` |
| 查文件直接引用方 | `references report.sql` |
| 查直接读写和间接影响 | `usage ERP.T_ORDER`、`impact ERP.T_ORDER` |
| 查来源与去向 | `upstream ADS.ORDER_REPORT`、`downstream ERP.T_ORDER` |
| 列出已识别的列与字段推导缺口 | `columns ODS.T_ORDER`、`column-issues` |
| 追溯字段、评估字段变更 | `upstream ADS.ORDER_REPORT.ORDER_ID`、`impact ERP.T_ORDER.ID` |
| 列出日志、诊断失败步骤（需配置 log_dir） | `logs`、`diagnose nightly-demo.log` |
| 查变量或连接的使用位置 | `variable DB_HOST`、`connection ERP` |
| 查疑似孤立任务、循环调用 | `inspect orphans`、`inspect cycles` |
| 查不同文件写同表、失效路径 | `inspect multiple-writers`、`inspect broken-references` |
| 汇总上述检查与解析问题 | `inspect all` |

查询默认 JSON。人工阅读可加 `--format markdown`。默认 `--limit 50`、`--depth 5`，深度受配置上限约束。深度仅作用于递归查询。截断时先缩小查询对象，再按需增大限制。`summary.total` 是当前深度内、条数截断前的行数。

退出码非零时先检查配置和服务。扫描成功表示快照写入成功，仍应查看 `failed`、`stale`、`issues`。空结果需结合异常项和扫描范围解释。
