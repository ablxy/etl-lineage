# Kettle 文件解读

KJB 先看 entries 中节点类型，再看 hops。NEXT 的 branch 可为 always、success 或 failure。enabled 为 false 的连线仅供核查。任务调用清单包含文件中声明的引用，包括不可达或仅在失败时运行的分支。判断执行顺序应从入口沿启用的分支追踪。

KTR 的 order/hop 连接步骤。TableInput 和 DBJoin 提取查询，TableOutput、InsertUpdate、Update、Delete 记录写入目标。Delete 表示删除操作，不能据此断言新增了数据。ExecSQL 按语句分别分析。SelectValues、输出映射和匹配键可用 search 查步骤属性。遇到 unsupported-step 应核对插件语义。

变量支持 `${NAME}`、`%%NAME%%` 和文件目录内置变量。局部参数默认值优先于显式配置的 properties。传参记录参数名和变量使用，调用时覆盖值需结合调度参数复核。相对引用优先按调用文件目录解析，再尝试项目根目录。Shell 仅提取常见路径和变量，不执行命令。
