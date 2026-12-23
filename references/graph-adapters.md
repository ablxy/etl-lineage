# 图数据库适配器开发

CLI 和 MCP 共用 `operations.execute`。每次图操作根据服务端配置创建一个 `GraphStore`，结束时关闭。扫描器负责解析文件，适配器负责读写和按需遍历，共享查询逻辑负责证据、方向、告警和结果截断。项目列表和本地日志列表无需访问图存储。

## 选择后端

在 application.yaml 或独立项目 YAML 中配置一个后端。配置对这份 YAML 里的所有项目生效。CLI 和 MCP 指向同一配置、同一图数据库和同一个项目根目录。

```yaml
graph:
  backend: neo4j
  options:
    uri: bolt://127.0.0.1:7687
    username: neo4j
    password_env: NEO4J_PASSWORD
    database: neo4j
```

省略 graph 时默认使用 Neo4j，也接受旧的顶层 neo4j 配置。两种写法只能选一种。`KETTLE_NEO4J_URI` 仅对 Neo4j 生效。新插件自行解析 options，建议只传密码环境变量名。客户端请求不能指定或切换插件。

切换前备份旧库。先在新库运行 init 和 doctor，核对 backend，再按项目 scan 重建。不会自动复制历史记录、双写或回退。对比 status、errors、column-issues 和关键上下游查询后再切换 MCP 配置。回退时恢复原配置并重启服务。

本仓库的 Compose 和部署脚本仍会启动 Neo4j。外部数据库使用独立的 Python 环境或自行构建包含插件的 MCP 镜像，部署时去掉对默认数据库服务的依赖。用 pip 安装内置驱动时选择 `.[neo4j]`。默认开发环境和双容器镜像都包含它。

## 运行独立示例

[示例包](../examples/graph-adapter/) 在本机 POSIX 文件系统用 JSON 快照演示插件注册、跨进程读取、版本检查和原子替换，仅供二开测试。它不需要数据库服务。以下命令从仓库根目录执行，需要 uv 和 Python 3.12。

```bash
uv venv --python 3.12 runtime/adapter-demo
uv pip install --python runtime/adapter-demo/bin/python . ./examples/graph-adapter
cat > runtime/adapter-demo.yaml <<EOF_CONFIG
graph:
  backend: example
  options:
    directory: "$PWD/runtime/demo-graph"
projects:
  - name: erp
    root: ../tests/fixtures/erp
    dialect: oracle
    default_connection: ERP
    properties: [kettle.properties]
EOF_CONFIG
export KETTLE_CONFIG="$PWD/runtime/adapter-demo.yaml"
runtime/adapter-demo/bin/kettle-ops init
runtime/adapter-demo/bin/kettle-ops doctor
runtime/adapter-demo/bin/kettle-ops scan --project erp
runtime/adapter-demo/bin/kettle-ops upstream ADS.ORDER_REPORT.ORDER_ID --project erp
runtime/adapter-demo/bin/kettle-ops-mcp --transport streamable-http --port 8766
```

最后一步启动只读服务，MCP 地址为 `http://127.0.0.1:8766/mcp`。调用 kettle_doctor 应看到 example，kettle_upstream 查询上述字段应包含 ODS.T_ORDER.ORDER_ID。测试后在当前终端执行 `unset KETTLE_CONFIG`。HTTP 维护使用 CLI，本地 stdio 可显式开启 `--allow-write`。

## 开发新插件

复制示例包并更换包名、模块名和入口名称。将数据库驱动声明为插件自己的依赖。在插件的 pyproject.toml 里注册工厂函数或类。

```toml
[project.entry-points."kettle_ops.graph_stores.v1"]
company_graph = "company_graph:CompanyStore"
```

`CompanyStore(options)` 返回 [GraphStore](../src/kettle_ops/graph/base.py) 子类实例。options 为字典。用 `from kettle_ops.graph import GraphStore, GraphQuery, GraphError` 导入接口，用 `kettle_ops.models` 导入 Graph、Node、Edge、Issue 和 uid。安装到 CLI 和 MCP 实际使用的 Python 环境，重启进程并将 graph.backend 设为 company_graph。入口名称用小写字母开头，后续只能使用小写字母、数字、下划线和短横线。neo4j 为保留名称。只安装可信插件，入口会以服务进程身份执行代码。

| 方法 | 约定 |
|---|---|
| health_check() | 只读检查，返回可公开的服务标识，连接异常要抛错 |
| initialize() | 建立约束和索引，可重复执行 |
| load(project) | 返回完整一致的 Graph，首次扫描前返回空 Graph |
| save(project, old, new) | 原子提交完整的逻辑变更，允许物理增量写入 |
| query(project, request) | 可选，返回覆盖这次查询的 Graph，默认调用 load |
| close() | 可选，释放连接和其他资源，失败时同样调用 |

保存时按项目隔离。以 `uid("Project", project)` 取项目节点，使用 attrs 中的 revision。事务内先锁定项目或使用等价的条件写入，当前版本等于 new 时按幂等成功处理，否则必须等于 old。首次写入的旧版本为空。版本冲突或关系端点缺失时回滚。保留节点 UID、关系 key、全部 attrs、文件状态和问题列表，避免把相同端点的不同步骤合并。可参考 [Neo4j 事务实现](../src/kettle_ops/graph/adapters/neo4j.py) 和 [图谱约定](graph-schema.md)。

GraphQuery 提供 command、value 和 depth。建议先沿用完整快照，通过测试后再按命令优化。内置适配器对 upstream 和 downstream 按层访问 Neo4j，对 impact、inspect 等复杂查询仍会读取整张项目图。优化时遵守以下约定。

- 返回项目节点和查询需要的节点、关系、问题、via 证据及 Transformation 注释。保留多条证据、自引用和同名候选。整个读取期间版本应一致。
- FLOWS_TO 从来源表指向目标表，DERIVED_FROM 从目标字段指向来源字段。共享查询逻辑负责统一输出方向。
- 判断深度截断需要再读取一跳。不要提前按结果条数裁剪图，客户端的 limit 由共享层处理。
- 可公开的错误使用 GraphError，避免包含口令、连接串和原始 SQL。其他驱动异常仅向调用者返回异常类型。

## 验收第三方适配器

在安装了插件和 pytest 的同一环境中运行。使用专用测试库，配置写入 graph 部分和 `projects: []`。测试会初始化库并写入两个随机命名的测试项目，测试结束后由测试库管理方统一清理。

```bash
KETTLE_TEST_GRAPH_CONFIG=/absolute/path/test.yaml \
  python -m pytest tests/integration/test_graph_store.py -k external -q
```

[契约测试](../tests/integration/test_graph_store.py) 将适配器结果与内存查询对照，覆盖读写、重开、幂等重试、项目隔离、删除、缺失端点回滚、版本冲突、深度截断和证据。另见 [MCP 生命周期测试](../tests/integration/test_mcp.py)。开发时建议再用业务样本逐一核对字段和表级上下游。
