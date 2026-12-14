# 像素抢答 · Project4

面向 Windows 本机及同一局域网的知识竞赛大厅：账号、多人房间、聊天、私信、人工/自动主持、抢答与答错重开、个人战绩、版本题库和像素动效。

全部聊天和比赛操作经过真实 TCP 服务。网页与 TCP 之间的网关每位用户各占一条 TCP 连接；测试机器人直接使用 TCP。

## 启动

本机双击项目根目录的 **`启动网站.bat`**，会启动服务并自动打开大厅；重复双击会复用已运行的大厅。启动失败时窗口保留错误提示，关闭浏览器不会停止服务。

在本项目目录打开 PowerShell。建议使用 Python 3.11。

新电脑首次安装：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

启动和停止：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start_local.ps1
powershell -ExecutionPolicy Bypass -File scripts/stop_local.ps1
```

启动后访问 [http://127.0.0.1:8104](http://127.0.0.1:8104)。网页监听 `0.0.0.0:8104`，TCP 核心只监听 `127.0.0.1:9104`。端口占用时脚本明确报错，不关闭其他服务。

也可以在当前终端直接运行，按 Ctrl+C 停止：

```powershell
.\.venv\Scripts\python.exe -m scripts.run
```

修改端口：启动脚本加 `-WebPort 8105 -TcpPort 9105`，或直接运行加 `--port 8105 --tcp-port 9105`。

## 账号与第一场比赛

1. 网页选择“注册”，输入唯一用户名、昵称、至少8字符的密码，再登录。首次无预设管理员或通用密码。
2. 主持人和两位玩家使用三个独立浏览器会话/浏览器配置文件。标签页保存各自会话；同一账号不能同时在线两次。
3. 人工模式：主持人创建房间，两位玩家加入，主持人开始，玩家抢答后选答案，主持人推进下一题。
4. 自动模式：至少两位玩家进入，所有在线成员准备后自动开始。系统自动下一题，房主也参加比赛。
5. 每场10题，每题总时限45秒，抢到后最多8秒作答。答对加10分；答错/超时后本题失去资格，其余人继续抢答。
6. 中途加入当前比赛为观战者。完成后可以查看我的战绩与逐题复盘；中断局保留记录但不计长期统计。

内置30道自编网络编程单选题，每个分类至少可组成十题。题干、答案和解析保存在 `quiz/questions.py`；管理员维护保存到 SQLite 新版本。

## 管理员初始化

本机执行交互式工具；密码不会出现在命令参数或日志中：

```powershell
.\.venv\Scripts\python.exe -m scripts.init_admin --username admin --nickname 题库管理员
```

创建后使用该账号登录网页，可新增、编辑、启用或停用题目，并查看真实实验报告索引。普通注册即使附加 `role=admin` 也不会取得管理权限。

## 局域网使用

查看运行电脑的 IPv4 地址（PowerShell `ipconfig`），让同一网络的另一台电脑或手机访问 `http://该IPv4:8104`。若 Windows 防火墙询问访问权限，仅按实际使用的专用网络放行。网络启用了访客隔离时，需改用允许设备互访的网络。

只需暴露网页端口，其他设备无需直接访问 TCP 核心。默认本地 HTTP/WS，适用于可信局域网课程演示，未部署公网或 TLS。

**第二台物理设备访问尚需人工验证**：加入房间、聊天、抢答答题各一次，并记录设备、地址及结果。本机的手机尺寸浏览器检查不能替代该项。

## 测试与真实实验

```powershell
.\.venv\Scripts\python.exe -m pytest -q --junitxml=logs/pytest-latest.xml
.\.venv\Scripts\python.exe -m scripts.experiments --duration 60 --scenario all
```

实验不使用正式账号数据：每次在 `logs/experiments/<run_id>/` 创建独立数据库和临时端口，三组分别为10个正常客户端、10个正常加1个慢读端、10个正常加1个半包端。每个正常客户端每秒发送4条聊天，期间持续实际抢答和结算。

每组保存 `samples.jsonl`、`server/events-*.jsonl`、`summary.json`、`results.csv`。延迟以同一进程高精度单调计时器，从发送前到正常客户端读完完整 CHAT 帧计算；错误率分母为实际发起聊天请求数，消息未送达另列。慢端必须实际触发队列满或写超时才算通过。

直接 TCP 命令行（使用已有账号）：

```powershell
.\.venv\Scripts\python.exe -m scripts.cli 用户名
```

登录后输入 `{"type":"LIST_ROOMS"}` 等 JSON；`/quit`退出。

## 工程结构和证据

- `quiz/protocol.py`：字节流边界；`transport.py`：独立队列与发送期限。
- `quiz/server.py`：TCP连接、会话恢复、心跳、请求去重；`commands.py`：房间和权限路由。
- `quiz/game.py`：纯同步竞赛状态机；`store.py`：账号、题目版本和事务战绩。
- `quiz/gateway.py`：WebSocket/TCP转发；`frontend/`：原创像素网页、本地字体与资源。
- `tests/`：协议、网络、持久化、竞赛、权限与网关回归。
- [协议和状态说明](docs/protocol.md)。

## 已知边界

- 断线恢复60秒，恢复当前房间与比赛快照；不提供完整离线消息补发。刷新自动恢复，显式退出结束会话。
- 在线状态为单进程内存；服务器重启后进行中比赛标中断，不恢复到原题。正式历史与题库仍保存。
- 同分并列名次，并列第一均算胜场。人工主持人不参加本场战绩统计。
- SQLite与单进程适用于本地课程规模，实测延迟仅代表报告记录的电脑与负载。
- Windows停止脚本只停止自己记录且身份核验一致的进程；强制停止的未完成比赛下次启动标中断。
- 聊天只保留本次进程内有限记录，不持久保存私信。登录凭据、密码摘要与恢复令牌不写事件日志。
- 没有邮箱找回密码、批量题库导入或公网部署。这些均未作为第一版功能。

原创像素插画为本项目生成；本地字体 Press Start 2P / Noto Sans SC 的授权文件保存在字体目录。

2026-10-20新增实时旋涡背景：WebGL逐像素绘制深青/铜橙流动色带，支持现有减少动效开关及不支持WebGL时自动回退。实现和验证见[Shader背景说明](docs/shader-background.md)。
