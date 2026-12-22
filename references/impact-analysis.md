# 表变更影响分析

1. 核对环境、库映射和表全名。重名时用 search 找出目标 UID。
2. 用 usage 区分读取和写入，分别核对输入 SQL、匹配键、输出字段和写入方式。关注 SELECT *、按位置写入以及类型和空值变化。
3. 用 downstream 查看每一跳的 via，再用 impact 汇总上下游涉及的读写文件、下游表和反向文件引用。affected_tables 只计下游表。affected_sqls 统计命中的 SQL 语句。
4. 对关键转换查 callers 和 flow，区分成功、失败及禁用路径。对有多个写入方的表检查运行时间窗与覆盖范围。
5. 报告给出直接改动位置、间接风险、未确认的动态引用和回归范围。用样本核对行数、主键唯一性、空值、聚合值和重跑幂等性。表级连通不能证明具体字段被消费。

## 字段级追溯

先用 `columns` 查看扫描识别的字段，再将完整字段名或 UID 传给 `usage`、`upstream`、`downstream` 或 `impact`。同名表与字段优先匹配表，跨库同名时使用 UID。字段影响统计中的 affected_columns 与 affected_tables 分别按下游字段和所属表去重。

- 值来源按 SQL 投影、别名、表达式、CTE、派生表和按位置对齐的 UNION 追溯。支持常见 INSERT SELECT、CTAS、UPDATE、MERGE。COUNT(*) 不依赖特定列。WHERE、JOIN 条件、匹配键单独记录读取，排查行数变化时同时检查表级影响和 usage。
- 缺少列顺序时，SELECT * 和省略目标列清单的 INSERT 可能无法推导。按物理顺序配置项目的 table_columns 后运行 update。优先采用「数据库标识:表全名」对应的列表，再尝试表全名。表结构变化后需同步维护。列表示例见 [配置模板](../config/projects.example.yaml)。
- KTR 沿启用的 HOP 传播字段，支持 SelectValues 选列、删除和重命名，以及 TableOutput 的同名或显式映射。InsertUpdate、Update 按 value 映射写入，单独的 key 仅作为匹配读取。禁用连线不会传播。
- 动态字段、无法消歧的多表列、复杂标量子查询、未知插件可能中断字段追溯。用 column-issues 定位已知缺口，结合 errors 和源码复核。字段清单只包含识别到的列，不表示已连接数据库校验表结构。
