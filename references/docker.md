# MCP 与 Neo4j 双容器部署

适用于分支 `feature/kettle-ops-mcp-two-containers`。在部署主机的仓库根目录执行以下命令。需要 Docker、Compose v2（支持 `up --wait`）、POSIX Shell 和 OpenSSL。首次构建需要能下载 Python 镜像、Debian 软件包和 PyPI 依赖。

## 1. 首次启动

```bash
./scripts/deploy.sh sample_retail sample_crm sample_faults
```

脚本在 .env 和 NEO4J_PASSWORD 环境变量都缺失时生成随机密码。已有 Neo4j 卷时保留首次初始化的密码。也可以先复制 .env.example 为 .env，填写 NEO4J_PASSWORD 和端口，再执行脚本。

脚本按以下顺序运行。手动部署时，先准备 .env，再依次执行这些命令。首次 update 会建立完整快照，后续按哈希增量同步。

```bash
docker compose up -d --build --wait --wait-timeout 150
docker compose exec -T mcp kettle-ops init
docker compose exec -T mcp kettle-ops update --project sample_retail
docker compose exec -T mcp kettle-ops update --project sample_crm
docker compose exec -T mcp kettle-ops update --project sample_faults
docker compose ps
```

两个常驻容器都使用 unless-stopped 重启策略。Compose 等待 Neo4j 健康后启动 mcp。初始化和扫描命令在 mcp 容器内执行，通过 `bolt://neo4j:7687` 访问数据库。Neo4j 将图谱保存在命名卷 kettle-ops_data 中。

## 2. 验证与接入

```bash
curl -fsS http://127.0.0.1:8765/health
docker compose exec -T mcp kettle-ops projects
docker compose exec -T mcp kettle-ops status --project sample_retail
docker compose exec -T mcp kettle-ops impact SHOP.ORDERS --project sample_retail
docker compose exec -T mcp kettle-ops upstream MART.CITY_DAILY.REVENUE --project sample_retail
docker compose exec -T mcp kettle-ops diagnose nightly-demo.log --project sample_retail
```

`/health` 返回 `{"status":"ok"}` 表示服务能读取配置、访问项目目录并通过 Neo4j 连接检查。用 status 确认扫描时间。零售样本的影响分析应命中四张下游表、两个 Job 和一个转换。

| 使用者 | 地址 | 用法 |
|---|---|---|
| MCP 客户端 | `http://127.0.0.1:8765/mcp` | 选择 Streamable HTTP，先调用 kettle_projects |
| 浏览器 | [Neo4j Browser](http://127.0.0.1:7474/browser/) | 用 neo4j 用户和 .env 中的密码登录 |
| 宿主机上的数据库客户端 | `bolt://127.0.0.1:7687` | 使用 Neo4j 驱动 |

Codex 客户端运行 `codex mcp add kettle-ops --url http://127.0.0.1:8765/mcp` 后，在新会话查询样本。客户端工具及参数见 [MCP 手册](mcp.md)。

默认三个端口都绑定部署主机的 127.0.0.1。MCP HTTP 接口提供 21 个只读工具，采用本机访问方式，无独立登录。若服务部署在另一台机器，可在客户端使用 SSH 隧道连接，将下面的 user 和 server 换成实际账号和地址。

```bash
ssh -N -L 8765:127.0.0.1:8765 user@server
```

保持隧道连接，客户端仍使用本地 MCP 地址。

## 3. 切换到实际项目

默认只读挂载仓库的 samples 目录。接入自己的数据时，将各项目和配置放在同一个专用目录下。例如部署主机上已有 /data/etl/erp 和 /data/etl/erp/kettle.properties，可在 .env 中添加一行。

```dotenv
KETTLE_DATA_DIR=/data/etl
```

在 /data/etl/projects.yaml 中配置项目。root 相对该 YAML 所在目录，properties 相对项目根目录。多个项目追加到 projects 列表中。每个环境使用独立项目名。

```yaml
projects:
  - name: erp_prod
    root: erp
    environment: prod
    dialect: oracle
    default_connection: ERP
    databases:
      ERP: oracle01/ERP
    properties: [kettle.properties]
```

已有项目升级时重新运行部署脚本并带上项目名，首次更新自动重建字段关系。可选配置见 [项目模板](../config/projects.example.yaml)。如需开启日志查询，请将日志目录放入只读挂载范围并设置项目的 `log_dir`。启用前确认所有能访问该 MCP 的本机客户端都可查看日志文件名和诊断结果。

挂载使用相同的宿主机和容器绝对路径，以兼容已有图谱中的路径。确保容器用户 UID 10001 可读取 YAML 和项目文件、遍历目录。Docker Desktop 需要共享该目录。只读挂载覆盖目录下的所有文件，请选择专用 ETL 目录。配置中的连接别名只填写库标识，数据库认证由 Compose 传入。

```bash
./scripts/deploy.sh erp_prod
docker compose exec -T mcp kettle-ops status --project erp_prod
docker compose exec -T mcp kettle-ops errors --project erp_prod
```

## 4. 日常维护

| 场景 | 在仓库根目录执行 |
|---|---|
| 源文件或 properties 变化 | `docker compose exec -T mcp kettle-ops update --project erp_prod` |
| 需要全部重新解析 | `docker compose exec -T mcp kettle-ops scan --project erp_prod` |
| 升级代码、修改 .env 后重建 | `./scripts/deploy.sh erp_prod` |
| 查看日志 | `docker compose logs --tail 100 mcp neo4j` |
| 暂停或恢复 | `docker compose stop` 或 `docker compose start` |
| 移除容器并保留数据卷 | `docker compose down` |

`docker compose down -v` 会删除数据库卷。升级前保管好 .env 和数据库备份。项目代码变化后可用定时任务运行表中的增量命令，工作目录设为仓库根目录。

## 5. 常见问题

- 端口占用时在 .env 修改 MCP_PORT、NEO4J_HTTP_PORT 或 NEO4J_PORT，重新部署并更改客户端地址。容器内部仍使用 8765、7474、7687。
- 健康检查返回 503 时运行 `docker compose exec -T mcp kettle-ops doctor`，检查数据目录权限、数据库状态和密码。已有卷的密码由数据库保存，单独修改 .env 后需同步核对数据库认证。
- MCP 客户端连接失败时先访问 /health。浏览器直接打开 /mcp 可能收到协议错误，请用支持 Streamable HTTP 的客户端发起握手。若使用代理，配置 127.0.0.1 直连。
- 查询提示项目尚未扫描时，先用 projects 核对项目名，再执行 update。图谱根目录与配置不符时核对挂载路径和环境。故障样本的两处文件损坏是 [预设测试场景](../samples/README.md)。
