# 图谱约定

所有节点带 KettleEntity 和具体类型标签。项目名隔离图空间，UID 对各段做 URL 转义。文件按相对路径区分，步骤带文件路径、步骤名和副本编号。表按项目、环境、数据库标识和大写表名区分。连接名映射优先于端点指纹，缺少端点时使用连接名。共享表按现存关系保留。

| 起点 | 关系 | 终点 |
|---|---|---|
| Project | CONTAINS | File |
| File | DEFINES | Job、Transformation、SQL、Script、Variable |
| Job、Transformation | DEFINES | Connection、局部 Variable |
| Job | HAS_ENTRY | JobEntry |
| JobEntry | CALLS、EXECUTES、NEXT | Job、Transformation、JobEntry |
| Transformation、Step | HAS_STEP、HOP | Step |
| Step、JobEntry | HAS_SQL、USES_CONNECTION | SQL、Connection |
| SQL、Step | READS、WRITES | Table |
| 引用者 | REFERENCES、USES_VARIABLE | File、Variable |
| Table | FLOWS_TO | Table |
| Table | HAS_COLUMN | Column |
| SQL、Step | READS_COLUMN、WRITES_COLUMN | Column |
| Column（目标） | DERIVED_FROM | Column（来源） |

字段 UID 由所属表 UID 和大写列名生成。多个文件可各自提供 HAS_COLUMN 证据，统计列时使用 DISTINCT。DERIVED_FROM 在图中从目标指向来源，CLI 和 MCP 的 source、target 统一按数据流方向展示。expression 是经字面量遮蔽的表达式摘要，source_line 记录投影所在行。READS_COLUMN 的 role 表示引用位置。日志诊断结果不写入图谱。

关系包含 source_file、step_name、line_number、resolution_status 和 evidence_type。CLI 简写为 file、step、line、status 和 evidence。static_parse 对应直接证据，inferred 对应同一 SQL 语句或连通步骤推导。via 保存证据节点 UID，CLI 展示其名称。

resolved 表示静态解析成功。partial 表示覆盖不完整，unresolved 表示缺少可确定的目标，dynamic 表示依赖运行时值。failed 表示从未成功解析。stale 是上次成功解析的结果，行号可能对应旧文件。源文件解析异常详见 errors。

## 字段来源类型

升级后按项目运行一次 `update`，扫描器会重新解析文件。字段节点 Column、写入关系 WRITES_COLUMN 和字段血缘关系 DERIVED_FROM 都带有 `origin_type`。它描述目标字段的生成方式，后续单纯改名保留之前的聚合、计算或生成类型。

| 类型 | 含义 |
|---|---|
| DIRECT | 直接读取或同名复制 |
| RENAME | 字段改名 |
| CALCULATED | 表达式计算、字符串处理等 |
| AGGREGATED | SUM、MAX、COUNT 等聚合 |
| CONSTANT | SQL 字面量或 Kettle 常量 |
| SYSTEM | 系统信息或当前时间等系统函数 |
| SCRIPT | 从脚本静态推断的赋值 |
| UNKNOWN | 证据不足，或同一字段存在多种写入类型 |

用 `columns` 查看每个字段的 `attrs.origin_type`。按字段查 `upstream` 时，即使上游列表为空，也可从 `summary.origin_type` 区分常量、系统生成和来源未知。若 `source_only` 为 true，当前项目只读该字段，CSV 和 Excel 输入按直接读取标记，外部表字段的生成方式未知。多个写入类型共存时，`origin_types` 列出各类型，可用 `usage` 逐条核对写入证据。遇到字段无法识别时，用 `column-issues` 和 `errors` 检查解析缺口。

## 数据集与推导依据

Dataset 表示文件输入或独立 SQL 的查询结果，通过 HAS_COLUMN 关联 Column。输入步骤使用 READS 关联 Dataset，独立 SQL 使用 PRODUCES 关联 Dataset。项目启用 `sql_datasets: true` 时，独立查询的输出可按 `DATASET.文件主名.字段名` 查询。文件内的后续查询加语句序号后缀。数据集和物理表独立计数。SETS_VARIABLE 表示变量赋值，动态脚本不保存变量值。

字段关系的 transformations 按来源记录中间计算和行号。self_reference 表示读取与写入同一列，例如回读前一批快照。analysis_notes 列出语法兼容、静态恢复和模板推断的限制。模板只看 #if 的第一个分支和一次 #repeat，@Link、动态表名、排序参数不执行，相关缺口见 errors 和 column-issues。对于省略写入列且缺少表结构的 INSERT，projected_columns 提供查询输出名供核对，不能据此确定目标列的物理顺序。
