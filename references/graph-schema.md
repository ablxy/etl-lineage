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

关系包含 source_file、step_name、line_number、resolution_status 和 evidence_type。CLI 简写为 file、step、line、status 和 evidence。static_parse 对应直接证据，inferred 对应同一 SQL 语句或连通步骤推导。via 保存证据节点 UID，CLI 展示其名称。

resolved 表示静态解析成功。partial 表示覆盖不完整，unresolved 表示缺少可确定的目标，dynamic 表示依赖运行时值。failed 表示从未成功解析。stale 是上次成功解析的结果，行号可能对应旧文件。源文件解析异常详见 errors。
