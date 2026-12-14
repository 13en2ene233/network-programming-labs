# 帧间 FRAME · Project1 开放短片放映室

Python HTTP 代理、两个独立内容节点、双码率 fMP4、独立会话 ABR、LRU 缓存、节点健康检查和真实故障实验均有实现。

> 首次运行请先按下方「重新部署」安装依赖并生成媒体文件。

## 打开成品

双击 `启动放映室.bat`，打开 **http://127.0.0.1:8101**。窗口保持运行；按 Ctrl+C 或双击 `关闭放映室.bat` 停止本次启动的三个服务。已有本项目服务时，启动按钮直接打开现有网站，不关闭其他项目。

|服务|地址|用途|
|---|---|---|
|代理与网页|127.0.0.1:8101|内容查询、会话、分片转发、播放、指标、实验控制|
|内容节点 A|127.0.0.1:9201|独立进程、独立素材副本|
|内容节点 B|127.0.0.1:9202|独立进程、独立素材副本|

端口被其他程序占用时明确报错，不终止已有进程。仅监听本机回环地址，不修改防火墙。无需账户、数据库或外部播放器服务。

## 如何演示

播放器旁的“画质选择”支持自动、固定 240p（视频目标 260 Kbps）、固定 360p（视频目标 1000 Kbps）。可在播放前选择，也可播放中切换；仅影响下一次分片请求，已缓冲画面保持原画质。固定模式继续测速，但不会自动升降档；切回自动后先低档，再按新反馈判断升档。全部分片下载完后请重播。并发实验中可选择目标会话，使用“目标会话画质 → 应用画质”独立设置。

1. 点击“开始放映”。首片为 240p，正常链路在两个合格样本后升到 360p。画面、音频和下载进度均来自真实分片。
2. 在“网络实验室”创建 3 或 5 个独立播放器。主播放器会停止，避免把 3 客户端实验变成 4 个。
3. 选一个会话，设为 500 Kbps。它的后续下载变慢并降档；其他会话继续播放。选择不限速可恢复。
4. 清空分片缓存，然后将一个节点“模拟停机”。后续未缓存分片由另一节点提供；两个节点都停用则显示明确错误。
5. 恢复节点。查看会话表、事件记录和 `logs/live/proxy.jsonl`。节点“模拟停机”返回真实 HTTP 503；命令行实验另有实际终止进程的验证。
6. 输入不存在的内容编号验证 404。点击另外两段短片可以重新建立独立会话。

## 素材与平台聚合

本地 3 个片段均取自 **Big Buck Bunny（2008）**，每段 64 秒，起点分别为 30、180、360 秒。不是三部不同电影。

- 官方下载：<https://download.blender.org/peach/bigbuckbunny_movies/BigBuckBunny_640x360.m4v.zip>
- 许可依据：<https://peach.blender.org/about/>，CC BY 3.0。
- 署名：**(c) copyright 2008, Blender Foundation / www.bigbuckbunny.org**。
- 改动：片段截取、缩放、H.264/AAC 转码及分片。没有宣称原作由学生创作。
- `media/source/provenance.json` 保存来源、许可、修改说明和原文件 SHA-256。
- 页面聚合 Blender Studio、Blender Video / PeerTube、Peach 官方入口。外部内容采用合法跳转，不下载受限媒体；本地分发机制仅用于上述获许可素材。

两个节点均保存完整副本，每个片段 16 个约 4 秒的分片。低档为 426×240 / 视频 260 Kbps，高档为 640×360 / 视频 1000 Kbps；音频均为 AAC 64 Kbps。源文件只有 360p，未将放大后的画面标为原生高清。

## 重新部署

在 Windows 下使用 Python 3.11 完成首次安装。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\prepare_media.py
.\.venv\Scripts\python.exe run.py --open
```

若一起复制了 `media/catalog.json`、`media/node-a`、`media/node-b` 和 `web/posters`，不必重新下载或转码。首次下载约 121 MB。运行时不依赖公网。不要复制其他机器的虚拟环境；当前虚拟环境的 Python 基础解释器来自工作区已有 Python 3.11。

## 测试与实验

运行以下命令生成测试结果和实验记录。

```powershell
.\.venv\Scripts\python.exe -m pytest tests -v -p no:cacheprovider --junitxml=logs\tests.xml
.\.venv\Scripts\python.exe scripts\experiment.py
```

也可双击 `运行验收.bat`。自动测试用端口 18101/19201/19202，实验用 18111/19211/19212，与网页服务隔离。每次实验创建带时间戳的目录，保存源站和代理 JSONL、客户端原始下载记录、JSON/CSV 汇总和 Markdown 报告。

启动器恢复测试另用 18301/19301/19302。实际节点退出后，启动器自动重启故障节点，代理和原会话保持运行；60 秒内每节点最多重启 3 次。网页“模拟停机”需点击恢复服务，不触发进程重启。

实验包含正常 1/3/5 客户端、单端限速、单端慢读、单端中断和节点进程失效。全部真实 HTTP 分片均校验 SHA-256。

**QoE 的区别**：命令行报告用 4 秒分片的缓冲模型估计首播/卡顿，不把它写成真实浏览器渲染测量。网页通过 `playing`、`waiting`、`ended` 事件记录实际首播、卡顿次数和卡顿时长，5 秒回报一次并在结束时补报。主动暂停不记为卡顿。

## 代码入口

- `cinema/server.py`：服务角色、会话、反馈校验、ABR、缓存、回源选择、健康检查、故障处理及 API。
- `web/main.js`：页面、独立播放器编排与实验控制。
- `web/player.mjs`：MediaSource 播放、接收测量、重试与会话清理。
- `web/playback-state.mjs`：真实首播/卡顿计时、暂停和跳转排除、异步操作归属。
- `scripts/prepare_media.py`：官方素材准备、对齐转码、完整性清单。
- `scripts/experiment.py`：并发和故障注入、原始样本和实验报告。
- `tests/test_backend.py`、`tests/test_supervisor.py`：后端及实际启动器故障恢复验收。
- `tests/playback-state.test.mjs`：前端计时状态测试（安装 Node.js 后可直接运行）。
- `docs/protocol.md`、`docs/acceptance-checklist.md`、`docs/demo-guide.md`：协议、逐项对应和答辩演示。

## 已知边界

- 单机教学作品，代理单进程；会话和缓存不持久化，重启需要重新播放。日志持久化。
- 支持桌面 Chromium / Edge 的 MediaSource；移动 Safari、跨物理设备和公网部署没有验收。
- 单个客户端的吞吐量由客户端实测并回报，服务器校验请求、字节数和数值范围；它不是不可信客户端的测速防作弊系统。
- 日志同步写本地文件，适用于本次 1/3/5 客户端规模；没有宣称生产级吞吐量或日志轮转。
- 允许跳到已缓冲的视频位置；尚未下载位置不支持随机 seek。ABR、缓存和故障恢复面向顺序分片播放。
- 只提供本地演示控制，不是公开互联网管理后台；鉴权令牌每次启动随机生成，来源限制和回环检查用于防止跨站控制。

技术参考：[FastAPI 自定义响应](https://fastapi.tiangolo.com/advanced/custom-response/)、[HTTPX 异步客户端](https://www.python-httpx.org/async/)、[MDN MediaSource](https://developer.mozilla.org/en-US/docs/Web/API/MediaSource)。
