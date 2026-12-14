# Checode

网络编程 Project3：代码静态检查与提交包体检平台。上传 Python 项目 ZIP 后，由协调器与两个独立 Worker 异步处理，生成可查询、可下载的报告。

核心性质：同一工作空间的重复请求映射到同一任务；节点失败时允许重新执行，但只接受一个权威最终结果。取消和执行失败也是可查询的终态，不能理解为任何错误输入都保证检查成功。

## 启动

Windows，Python **3.11**。在本目录打开 PowerShell，首次运行：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py --open
```

若 `py -3.11` 不存在，请先安装官方 Python 3.11，或使用现有 Python 3.11 的完整路径创建环境。不要复制其他电脑的 `.venv`。安装完成后，可直接双击 `Start-Checode.cmd`。

`requirements.txt` 固定直接依赖；`requirements-lock.txt` 记录本次验证的全部安装版本，需要复现同一依赖环境时可用 `pip install -r requirements-lock.txt`。

启动器按顺序启动协调器、Worker-A、Worker-B。本机打开 http://127.0.0.1:8103/ 。默认监听 `0.0.0.0:8103`，只运行一个协调器实例，SQLite 保存在本机磁盘。使用 Ctrl+C 或双击 `Stop-Checode.cmd` 停止这次启动的服务；输入、任务和报告保留。

其他端口：`.\.venv\Scripts\python.exe run.py --port 8105 --open`。仅本机使用可加 `--host 127.0.0.1`。运行日志位于 `logs/live-时间/`。

## 使用

运行 `.\.venv\Scripts\python.exe scripts\make_samples.py` 生成下文的三个示例压缩包。

1. 每批选择 1～5 个 ZIP，每个不超过 2 GiB；每个 ZIP 是独立任务，最多 200000 个文件/目录条目（文件数也不超过 200000）。文件在上传区逐条显示，可继续添加或逐个移除；移除选择不会删除已提交任务。
2. 两类检查默认同时选择，也可仅选一类。必需材料默认全选，可以取消其中任意项。
3. 点击开始，查看排队/执行状态、节点、轮次、阶段和时间线；活动任务可取消。
4. 成功后下载 HTML 可读报告或 JSON 数据。报告中的语法错误、缺失材料属于检查发现，任务本身仍是 `SUCCEEDED`。
5. 相同用户、相同 ZIP 字节、相同检查配置和检查器版本，会复用排队中、运行中或已成功的任务。失败或取消后重新提交可创建新任务。

如果原文件只需在语法解析器指出的位置补一个冒号，且补齐后通过整份文件的 Python 3.11 复检，任务详情会出现「下载修正文件 ZIP」。下载包只包含改过的 `.py`，按原路径组织。可上传 `samples/syntax-repair-demo.zip` 演示。原始文件和检查结论保留。

`samples/normal-project.zip`：正常项目；`samples/issues-project.zip`：包含语法错误与缓存文件。源代码只用 AST 解析，不会运行上传程序、导入模块、安装依赖或执行测试。

首次访问自动建立随机凭据的工作空间，无固定演示账号。“我的工作空间”可以备份/恢复凭据。清空浏览器存储后必须用备份恢复才能查询原任务。localhost、IP 地址、不同浏览器分别保存工作空间；想查看同一任务需恢复同一凭据。不要公开凭据。

节点管理使用 `data/keys.json` 的 `admin` 字段；Worker 使用同文件的 `worker` 字段。管理凭据不是普通用户凭据，不要放入提交包。管理窗口关闭后清除页面内存中的管理凭据。

## 局域网访问

服务主机和客户端连接同一路由器，其他设备访问 `http://主机IPv4:8103/`，不能填写 `127.0.0.1`。通过 `ipconfig` 找有默认网关的实际网卡，忽略 VPN、VMware、VirtualBox 和 169.254 地址。换网后应重新确认本机地址。

本机通过此 LAN IP 访问 `/api/health` 已返回 200；**尚未用第二台物理设备验证**。如果第二台设备打不开，检查路由器客户端隔离和 Windows 防火墙。不要关闭整个防火墙；可以在可信局域网中由管理员建立仅允许 TCP 8103、来源 LocalSubnet 的入站规则。项目不自动修改系统网络设置。当前使用 HTTP，限可信教学局域网；公网部署需要 HTTPS、身份管理和流量限制。

已验证 5 个独立用户并发提交共 15 个文件；这不是硬性“只能 5 人”的限制，也不是最大容量测试。浏览器同时上传 2 个文件，两个 Worker 同时处理 2 个任务，其余排队。每用户最多 20 个活动任务，全局最多 100 个。

## 自动验证

双击 `Verify-Checode.cmd`，或运行：

```powershell
.\.venv\Scripts\python.exe scripts/verify.py
```

先运行 pytest，再运行真实 HTTP/多进程故障实验。实验独占 **18103、18104**，使用单独数据目录，不停止 8103 的正常服务。会终止它自己启动的 Worker 和协调器来模拟故障。结果保存在 `logs/experiment-时间-编号/`，每次独立生成。

重新打包：`.\.venv\Scripts\python.exe scripts/package.py`，自动选取最近完成的九场景实验，生成 `dist/Checode-source.zip`。可通过 `--experiment logs/experiment-具体目录` 指定证据。打包脚本白名单收集文件，校验已知运行密钥没有混入，并生成 SHA-256 文件清单。

## 文件导航

| 文件 | 用途 |
|---|---|
| `checode/server.py` | HTTP API、权限校验、输入保存、租约扫描 |
| `checode/store.py` | SQLite 事务、幂等、领取/续租/结果裁决、取消 |
| `checode/worker.py` | 独立 Worker、子进程、超时和回复重试 |
| `checode/processors.py` | ZIP 安全检查、代码 AST、提交包体检 |
| `checode/reports.py` | 独立 HTML 报告 |
| `web/` | 实际前端与代码打字动效，无构建依赖 |
| `tests/test_checode.py` | 并发、失效租约、取消、恢复、输入边界测试 |
| `scripts/experiment.py` | 真实进程故障与丢回复代理实验 |
| [设计与协议](docs/DESIGN.md) | 架构、状态图、接口、数据字典、正确性论证 |
| [现场演示](docs/DEMO.md) | 演示顺序、关键代码解释和限制 |

数据在 `data/` 下，备份前停止服务并整体复制。数据库记录了输入和结果的绝对路径，恢复时应保留原目录位置；跨路径迁移需调整索引，本版未提供自动迁移工具。不要在运行时直接复制单个 SQLite 文件。没有自动过期删除或垃圾回收，长期使用需要监控磁盘空间。

任务详情顶部先显示检查结论和各项通过情况，再显示问题优先的详细数据；执行节点、任务编号和时间线在折叠区域。语法/读取错误或选定必需材料缺失为未通过，跳过源文件或没有 Python 源码为检查不完整；重复文件和缓存仅为整理建议。执行失败不等于代码检查未通过。
