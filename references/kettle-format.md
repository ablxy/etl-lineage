# Kettle 文件解读

KJB 先看 entries 中节点类型，再看 hops。NEXT 的 branch 可为 always、success 或 failure。enabled 为 false 的连线仅供核查。任务调用清单包含文件中声明的引用，包括不可达或仅在失败时运行的分支。判断执行顺序应从入口沿启用的分支追踪。

KTR 的 order/hop 连接步骤。TableInput 和 DBJoin 提取查询，TableOutput、InsertUpdate、Update、Delete 记录写入目标。Delete 表示删除操作，不能据此断言新增了数据。ExecSQL 按语句分别分析。SelectValues、输出映射和匹配键可用 search 查步骤属性。遇到 unsupported-step 应核对插件语义。

变量支持 `${NAME}`、`%%NAME%%` 和文件目录内置变量。局部参数默认值优先于显式配置的 properties。传参记录参数名和变量使用，调用时覆盖值需结合调度参数复核。相对引用优先按调用文件目录解析，再尝试项目根目录。Shell 仅提取常见路径和变量，不执行命令。

## 资源库导出和文件采集

`rep_name` 调用按项目的 `repository_root` 和资源库中的目录、对象名匹配导出文件。默认从项目根目录开始。找不到时会记录 broken-reference，并保留资源库路径，避免把同名文件误连到其他任务。SET_VARIABLES 记录配置文件引用，SIMPLE_EVAL 和 EVAL 记录可识别的变量名。脚本只做静态分析。

项目可以按需使用以下配置。将作业路径换成实际负责装载的 KJB 资源库路径。

```yaml
    repository_root: kettle
    stream_load_jobs: ["/base/load_json.kjb"]
    sql_datasets: true
```

- ExcelInput 和 CsvInput 按导出元数据创建逻辑输入，例如 `CSV.ORDERS` 代表 orders.ktr 的 CSV 输入。扫描无需读取实际 Excel、CSV 或远程数据。多个同名输入请用 UID 消歧。
- 可沿启用路径追踪 SelectValues、GroupBy、SortRows、SwitchCase、ReplaceString、RegexEval、Constant 和 SystemInfo。ScriptValueMod 只推断简单赋值、中间变量和部分条件引用。分支汇合时仅保留同一步骤同一来源同名字段的一条代表路径。仅由常量或系统信息生成的列可通过 usage 查看。
- 只有明确列入 stream_load_jobs 的 JobExecutor 才按 db_name、table_name 和 json_value 推断写入。要求静态库表名、直连 JsonOutput、输出字段与参数匹配。目标列按 JSON 键名推断。需结合被调用作业、装载配置和物理表结构验证。
- 遇到损坏的 JsonOutput 和紧邻的同名完整重复段时，解析器仅在损坏形式明确且前缀一致时尝试跳过残段，并再次严格解析。结果标注 xml-recovered，原文件及行号保持不变。其他 XML 错误沿用失败或过期处理。
