# Kettle Ops Skill

用 Python 静态分析本地 Pentaho Kettle 项目，通过 Neo4j 保存可追溯的任务依赖和表级血缘。可以从 CLI 独立运行，或将整个仓库作为 [Agent Skill](SKILL.md) 使用。扫描器只读取配置范围内的文件，不启动 Kettle、不连接业务库、不执行项目 SQL 和 Shell。

## 运行示例

需要 uv、Docker 和 Docker Compose。项目锁定 Python 3.12。在仓库根目录执行以下命令。

```bash
uv sync --locked
uv run --locked python scripts/bootstrap.py
docker compose up -d --wait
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

## MCP 接入

MCP 客户端可通过 stdio 或本机 Streamable HTTP 调用查询、血缘、影响分析和巡检工具。默认只读。Codex 接入样本时，在仓库根目录运行以下命令。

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

首版按大写表名匹配，需人工复核大小写敏感标识符、默认 schema、同义词和调用参数覆盖。暂未实现完整 Java properties 转义、动态 SQL 执行、字段级血缘或生产日志接入。复杂查询和更新在内存中处理单个项目图，大项目部署前应按实际规模评估内存与耗时。

## 开发验证

```bash
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
# 仅用于本地测试数据库。使用随机项目名，结束后清理该测试项目。
KETTLE_TEST_NEO4J=1 uv run --locked pytest -q
```

核心代码在 src/kettle_ops。新增 KTR 步骤时在 parsers/kettle.py 中注册处理函数，返回输入来源和写入目标，再添加独立数据流与禁用连线测试。
