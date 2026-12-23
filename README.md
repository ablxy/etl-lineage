# Kettle Ops · MCP 与 Neo4j 单容器部署

用 Python 静态分析本地 Pentaho Kettle 项目，通过 Neo4j 保存可追溯的任务依赖、表级和字段级血缘。可以从 CLI 独立运行，或将整个仓库作为 [Agent Skill](SKILL.md) 使用。扫描器只读取配置范围内的文件，不启动 Kettle、不连接业务库、不执行项目 SQL 和 Shell。

## 单容器部署

`main` 只启动一个名为 `mcp` 的 Compose 服务，容器内运行 Neo4j 5.26、MCP HTTP 服务和扫描 CLI。宿主机需要 Docker、Compose v2、POSIX Shell 和 OpenSSL。需要独立管理数据库时，可继续使用 [双容器分支](https://github.com/ablxy/etl-lineage/tree/feature/kettle-ops-mcp-two-containers)。

| 容器内组件 | 职责 | 宿主机入口 |
|---|---|---|
| MCP | 提供 21 个只读工具，CLI 负责扫描和同步 | `http://127.0.0.1:8765/mcp` |
| Neo4j | 持久化节点、关系及扫描记录 | [Neo4j Browser](http://127.0.0.1:7474/browser/) 和 `bolt://127.0.0.1:7687` |

```mermaid
flowchart LR
    Agent[MCP 客户端] -->|Streamable HTTP| MCP
    Files[Kettle 项目目录] -->|只读挂载| MCP
    subgraph mcp [单个 Docker 容器]
        MCP[Python 服务与 CLI] -->|bolt://127.0.0.1:7687| DB[(Neo4j)]
    end
    DB --> Volume[(kettle-ops_data)]
```

**已有双容器部署**请先按 [迁移步骤](references/docker.md#从双容器迁移) 停止旧实例，保留原数据卷和 `.env`。两个数据库进程不能同时使用同一数据目录。

### 从零启动

```bash
git clone -b main https://github.com/ablxy/etl-lineage.git
cd etl-lineage
./scripts/deploy.sh sample_retail sample_crm sample_faults
```

已有此分支的本地仓库可直接运行最后一行。脚本在首次部署时生成随机数据库密码并保存到 `.env`，构建镜像并启动容器。容器会等待 Neo4j 可连接并创建图谱约束，随后启动 MCP 服务。健康检查通过后，脚本依次同步命令行指定的项目。重复执行时复用已有密码和数据卷。故障样本有意包含两个损坏文件，预期报告 11 个异常或不确定项。

```bash
docker compose ps
curl -fsS http://127.0.0.1:8765/health
docker compose exec -T mcp kettle-ops downstream SHOP.ORDERS --project sample_retail
```

应只看到一个状态为 healthy 的 mcp 容器，健康检查应返回 `{"status":"ok"}`。订单查询应列出 4 张下游表。用 Codex 接入正在运行的 MCP 容器时执行以下命令。

```bash
codex mcp add kettle-ops --url http://127.0.0.1:8765/mcp
```

在新会话里可以问「用 kettle-ops 查询 sample_retail 的 SHOP.ORDERS 会影响哪些任务」。其他 MCP 客户端选择 Streamable HTTP 并填写同一 URL。部署地址、端口、真实项目挂载、更新与排错详见 [单容器部署手册](references/docker.md)。

## 从日报收入追到支付金额

升级已有部署时也运行 `./scripts/deploy.sh sample_retail sample_crm sample_faults`。新解析器会在首次更新时重建字段信息，后续继续增量更新。已有自定义项目请把参数换成自己的项目名。

```bash
docker compose exec -T mcp kettle-ops columns MART.CITY_DAILY --project sample_retail
docker compose exec -T mcp kettle-ops upstream MART.CITY_DAILY.REVENUE --project sample_retail
docker compose exec -T mcp kettle-ops impact SHOP.PAYMENTS.AMOUNT --project sample_retail
docker compose exec -T mcp kettle-ops column-issues --project sample_retail
```

按数据流方向，零售样本的金额经过以下三跳。每一跳都能查到源文件和行号。

| 来源字段 | 目标字段 | 依据 |
|---|---|---|
| SHOP.PAYMENTS.AMOUNT | STG_CN.ORDERS.AMOUNT | [采集转换](samples/retail/trans/load.ktr) 的读取、字段标准化和写订单步骤 |
| STG_CN.ORDERS.AMOUNT | DW.FACT_SALES.AMOUNT | [销售明细 SQL](samples/retail/sql/fact.sql) |
| DW.FACT_SALES.AMOUNT | MART.CITY_DAILY.REVENUE | [日报 SQL](samples/retail/sql/daily.sql) 的 `SUM(amount)` |

在 [Neo4j Browser](http://127.0.0.1:7474/browser/) 中用 `neo4j` 和本地 `.env` 中的密码登录，执行下面的查询可查看图形。图中箭头从目标列指向来源列。

```cypher
MATCH p = (:Column {project: 'sample_retail', name: 'MART.CITY_DAILY.REVENUE'})
          -[:DERIVED_FROM*1..5]->(:Column)
RETURN p
```

通过 MCP 查询时，可直接问「用 kettle-ops 追溯 sample_retail 的 MART.CITY_DAILY.REVENUE，列出每一步的表达式、文件和行号」。也可直接调用 `kettle_upstream`，传入 `{"project":"sample_retail","table":"MART.CITY_DAILY.REVENUE"}`。

`usage` 可查看只用于过滤、关联、匹配的字段。字段来源不明确时先检查 `column-issues` 和 `errors`。跨库同名字段用 `columns` 或 `search` 返回的 UID 查询。详见 [字段追溯范围](references/impact-analysis.md)。

## 定位日志中的失败步骤

```bash
docker compose exec -T mcp kettle-ops logs --project sample_retail
docker compose exec -T mcp kettle-ops diagnose nightly-demo.log --project sample_retail
```

[合成日志](samples/retail/logs/nightly-demo.log) 第 3 行报告写入失败，第 4 行包含重复键异常。首条结果指向 `trans/load.ktr` 的「写订单」。日志按需读取，默认关闭，在项目中配置 `log_dir` 后启用。见 [日志格式与诊断范围](references/troubleshooting.md)。

## 本地 Python 开发示例

需要 uv、Docker 和 Docker Compose。项目锁定 Python 3.12。在仓库根目录执行以下命令。

```bash
uv sync --locked
uv run --locked python scripts/bootstrap.py
docker compose up -d --build --wait --wait-timeout 150
uv run --locked kettle-ops doctor
uv run --locked kettle-ops init
uv run --locked kettle-ops scan --project erp
uv run --locked kettle-ops impact ERP.T_ORDER --project erp --format markdown
```

初始化脚本只创建缺失的本地配置和随机口令文件。也可手动复制两个 YAML 模板，并在 .env 中设置 NEO4J_PASSWORD。密码和本地配置已被 Git 忽略。默认在本机开放 Bolt 7687 和 Neo4j Browser 7474 端口，端口冲突可在 .env 中设置 NEO4J_PORT。数据库保存在命名卷 kettle-ops_data。使用 `docker compose stop` 停止服务，保留数据卷和首次设置的密码。

默认项目 erp 指向 [测试数据](tests/fixtures/erp)，环境为 demo。预计登记 6 个文件。订单血缘为 `ERP.T_ORDER → ODS.T_ORDER → ADS.ORDER_REPORT`。客户数据流独立。可通过以下命令核对调用链和推导依据。

```bash
uv run python scripts/kettle.py status --project erp
uv run kettle-ops callers order.ktr --project erp
uv run kettle-ops downstream ERP.T_ORDER --depth 2 --project erp
uv run kettle-ops inspect all --project erp
uv run kettle-ops update --project erp
```

更多 [合成样本与实测结果](samples/README.md) 覆盖零售结算、跨库同名会员表、故障巡检和 100 文件增量更新。

## 本地 stdio 接入

使用本地 Python 环境时，也可以让 Codex 按需启动 stdio 服务。与上面的 HTTP 接入方式二选一。

```bash
codex mcp add kettle-ops -- "$PWD/.venv/bin/kettle-ops-mcp" --config "$PWD/samples/projects.yaml"
```

详见 [MCP 客户端配置、工具参数和写入模式](references/mcp.md)。

## 接入实际项目

在本地 config/projects.yaml 的 projects 列表增加一项。新项目、不同根目录和各运行环境建议使用独立的项目名。相对 root 以 YAML 所在目录为基准，properties 路径以项目根目录为基准。也可以用 `--config` 指定包含 neo4j、analysis、projects 的单个 YAML。

```yaml
  - name: erp_prod
    root: /data/etl/erp
    environment: prod
    dialect: oracle
    default_connection: ERP
    databases:
      ERP: oracle01/ERP
      ERP_REPORT: oracle01/ERP
    properties:
      - /data/etl/config/kettle.properties
    # 以下为可选配置，列顺序须与实际表结构一致
    table_columns:
      "oracle01/ERP:ERP.T_ORDER": [ID, AMOUNT, CREATED_AT]
    log_dir: logs
```

- dialect 采用 SQLGlot 方言名。SQL、Shell 和 properties 默认按 utf-8-sig 解码，可通过 encoding 调整。XML 使用自身编码声明。
- include、exclude 使用相对路径 glob，支持 **，忽略大小写。目录扫描跳过符号链接。properties 显式列出的文件即使在项目外也会登记，后列文件覆盖先列文件。其余 properties 文件只登记定义，避免混合环境。
- databases 将连接别名映射到稳定的物理库标识，值中不要放连接串和密码。独立 SQL 按 default_connection 解析。要将独立 SQL 与 KTR 指向同一库，显式配置对应映射。不同库使用不同标识。
- 首次运行 `uv run kettle-ops scan --project erp_prod`。之后用 update 计算文件哈希并跳过未变文件。修改配置会触发重新解析，清单变化会复查引用。扫描以项目为单位事务写入差异，冲突时回滚并提示重试。解析失败的文件保留旧关系并标记 stale。请检查 errors 和 warnings。

## Agent 与自动更新

将完整仓库放入 Agent 的技能目录并命名为 kettle-ops，或从 Agent 的技能目录链接到本仓库。确保解释器能读取本地配置。其他工作目录可调用 `uv run --project /path/to/kettle-ops --locked kettle-ops status --project erp`。查阅 [命令手册](references/commands.md) 和 [图谱约定](references/graph-schema.md)。

完成 uv sync 后，`scripts/update.sh erp_prod` 可在任意目录运行。以下为可选的定时更新示例，替换绝对路径和项目名后配置到本机 crontab。也可将同一个脚本调用加入已有 post-merge Hook。项目不会自动安装定时任务或更改源库 Hook。

```cron
15 2 * * * /path/to/kettle-ops/scripts/update.sh erp_prod
```

## 覆盖范围

支持 KJB 调用和分支、[常见 KTR 步骤](references/kettle-format.md)、多语句 SQL、静态变量、文件引用和基础巡检。SQL 支持 SELECT、INSERT SELECT、CTAS、UPDATE、DELETE、MERGE、TRUNCATE、JOIN、CTE 和子查询。同一语句或启用的 HOP 路径产生可追溯的推导关系。对同一输入输出步骤保留一条最短路径。

表名和字段名统一转为大写匹配，需人工复核大小写敏感标识符、默认 schema、同义词和调用参数覆盖。完整 Java properties 转义、动态 SQL 执行、远程日志采集和自动重跑尚未覆盖。复杂查询和更新在内存中处理单个项目图，大项目部署前应按实际规模评估内存与耗时。

## 开发验证

```bash
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
# 仅用于本地测试数据库。使用随机项目名，结束后清理该测试项目。
KETTLE_TEST_NEO4J=1 uv run --locked pytest -q
# 独立临时数据卷和随机本机端口，验证容器重建后能查到原有血缘
./scripts/test-single-container.sh
```

核心代码在 src/kettle_ops。新增 KTR 步骤时在 parsers/kettle.py 中注册处理函数，返回输入来源和写入目标，再添加独立数据流与禁用连线测试。
