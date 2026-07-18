# 扩充内置资产目录设计

## 目标

将 SmartOps 从 Linux、Nginx、Caddy 三种内置平台扩展为覆盖常见运维对象的资产目录，并准确区分“可纳管”和“已具备巡检或执行适配”的能力。

## 内置资产

- 主机：Windows Server、Unix 主机。
- 数据库：MySQL/MariaDB、PostgreSQL、SQL Server、Oracle、Redis、MongoDB。
- Web 与中间件：Apache HTTP Server、Tomcat、HAProxy、RabbitMQ、Kafka、Elasticsearch。
- 网络与基础设施：网络设备、防火墙、负载均衡、Docker 主机、云账号。

现有 Linux 主机、Nginx、Caddy 保持不变，仍为“可执行”。新增平台均为“仅纳管”：可进入资产树、创建资产、绑定凭据并展示默认协议和端口；不会出现在巡检任务、规则或 Playbook 的适用范围中。

## 数据与兼容性

资产平台由 \`ensure_asset_catalog()\` 在读取时幂等初始化。扩充 \`BUILTIN_PLATFORMS\` 即可让新旧数据库自动拥有新平台，不新增表结构，也不修改存量资产。内置平台只会在不存在时插入，绝不覆盖用户已有的平台记录。

| 平台 | 分类 | 协议 | 端口 |
| --- | --- | --- | --- |
| Windows Server | 主机 | WinRM | 5986 |
| Unix 主机 | 主机 | SSH | 22 |
| MySQL/MariaDB | 数据库 | MySQL | 3306 |
| PostgreSQL | 数据库 | PostgreSQL | 5432 |
| SQL Server | 数据库 | MSSQL | 1433 |
| Oracle | 数据库 | Oracle | 1521 |
| Redis | 数据库 | Redis | 6379 |
| MongoDB | 数据库 | MongoDB | 27017 |
| Apache HTTP Server | Web 服务 | SSH | 22 |
| Tomcat | 中间件 | SSH | 22 |
| HAProxy | Web 服务 | SSH | 22 |
| RabbitMQ | 中间件 | AMQP | 5672 |
| Kafka | 中间件 | Kafka | 9092 |
| Elasticsearch | 中间件 | HTTPS | 9200 |
| 网络设备 | 网络设备 | SNMP | 161 |
| 防火墙 | 网络设备 | SNMP | 161 |
| 负载均衡 | 网络设备 | HTTPS | 443 |
| Docker 主机 | 容器 | SSH | 22 |
| 云账号 | 云资源 | HTTPS | 443 |

协议仅用于资产和凭据的登记展示；本次不新增 WinRM、数据库、SNMP 或云 API 连接器。

## 验收

- 空数据库和既有数据库的资产平台接口都返回 22 个内置平台。
- 新平台均为内置、启用、仅纳管，分类、协议和默认端口正确。
- 既有三种平台的名称、分类和 \`execution\` 能力不变。
- 选择 MySQL 后端口预填 3306；选择网络设备后端口预填 161。
- 后端测试和中心端生产构建通过。
