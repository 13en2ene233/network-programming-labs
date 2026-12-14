# 网络编程实验室

这学期做的六个 Python 网络编程项目，每个目录都能单独使用。想快速看效果，可以从 **[弱网 UDP 文件传输](project2/)** 开始。只需要 Python 3.11 和一个浏览器。

```powershell
git clone https://github.com/13en2ene233/network-programming-labs.git
cd network-programming-labs\project2
py -3.11 -m udp_transfer web --open
```

在「接收端」点击「开始监听」，再到「发送端」选择 `samples/observations.txt` 并发送。两端会各算一次 SHA-256 文件摘要，结果相同就能确认文件内容一致。换个大一点的文件，开启模拟丢包，观察哪些分片需要重传，试试中途暂停后继续。

## 挑一个实验

| 项目 | 可以动手试什么 | 从这里读代码 | 独立仓库 |
| --- | --- | --- | --- |
| [01 · 帧间放映室](project1/) | 播放时给节点限速或模拟停机，观察画质切换和缓存命中 | [HTTP 代理与分片调度](project1/cinema/server.py) | [frame-adaptive-streaming](https://github.com/13en2ene233/frame-adaptive-streaming) |
| [02 · UDP 文件传输](project2/) | 比较固定和自适应重传超时，观察滑动窗口如何推进 | [发送端](project2/udp_transfer/sender.py) · [协议](project2/docs/protocol.md) | [reliable-udp-transfer](https://github.com/13en2ene233/reliable-udp-transfer) |
| [03 · Checode](project3/) | 上传含语法错误的 ZIP，观察任务领取、失败重试和结果去重 | [任务存储](project3/checode/store.py) · [执行节点](project3/checode/worker.py) | [checode](https://github.com/13en2ene233/checode) |
| [04 · 像素抢答](project4/) | 用两个账号进同一房间，试试同时抢答和断线重连 | [TCP 协议](project4/quiz/protocol.py) · [比赛规则](project4/quiz/game.py) | [pixel-quiz-tcp](https://github.com/13en2ene233/pixel-quiz-tcp) |
| [05 · JobLens](project5/) | 用模拟响应测试分页、清洗和去重，从统计值追溯到原始记录 | [采集流程](project5/backend/services/collector.py) · [数据字典](project5/docs/data-dictionary.md) | [joblens](https://github.com/13en2ene233/joblens) |
| [06 · PulseLab](project6/) | 注入证书错误和 HTTP 503，比较两个探测点在哪一步失败 | [探测逻辑](project6/p6/probe.py) · [告警状态](project6/p6/store.py) | [pulselab](https://github.com/13en2ene233/pulselab) |

## 安装和启动

以下命令适用于 Windows PowerShell。先进入要运行的项目目录，为它单独创建 Python 3.11 虚拟环境。项目二只在跑测试时需要安装依赖。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

| 项目 | 首次准备 | 启动入口 |
| --- | --- | --- |
| 01 | `.\.venv\Scripts\python.exe scripts\prepare_media.py` 下载并转码开放影片 | `启动放映室.bat` · 8101 |
| 02 | 自带小型示例文件 | `Start-Web.cmd` · 8972 |
| 03 | `.\.venv\Scripts\python.exe scripts\make_samples.py` 生成练习用 ZIP | `Start-Checode.cmd` · 8103 |
| 04 | 在网页注册本地账号 | `启动网站.bat` · 8104 |
| 05 | [配置 MySQL](project5/README.md)，也能直接跑离线测试 | `启动JobLens网站.bat` · 8001 |
| 06 | 默认在本机运行两个探测进程，无需虚拟机 | `Start-Project6.cmd` · 8106 |

在对应目录执行 `.\.venv\Scripts\python.exe -m pytest -q` 可运行 Python 测试。项目一先准备媒体。项目五的可选集成测试需要额外环境。

这些项目用于本机或可信局域网实验。项目三和四的默认网页服务允许局域网连接，请勿直接暴露到公网。项目六只对自建目标做故障演练。

## PulseLab 本机实验

在 `project6` 安装依赖后，双击 `Start-Project6.cmd`，打开 [本机监控台](http://127.0.0.1:8106/)。首次启动自动生成实验用证书与密钥，保存在 `data/`。实验仅访问自建的课程门户和 API。

1. 等待 A、B 两个探测点都显示正常，在「故障演练」中注入双故障。
2. 打开「告警事件」。门户在 TLS 证书校验时停止，API 完成了连接和握手，随后返回 HTTP 503。
3. 暂停 B 上报约 15 秒再恢复，比较采样时间和中心接收时间。最后点击「全部恢复」。
4. 也可以直接在浏览器打开 [离线复盘页面](project6/p6/web/diagnosis.html) 的本地副本。运行 `.\.venv\Scripts\python.exe -m scripts.diagnosis` 可重新校验并生成这个页面。

可选的双机模式需要可信的 Linux 虚拟机。请先在 `Start-Project6-VM.cmd` 中替换示例地址和 SSH 用户，并为来宾机配置免交互 SSH、`flock` 和 `/opt/project6-p6/runtime/python/bin/python3.11`。默认本机模式无需配置这些内容。详见[协议与状态](project6/docs/protocol.md)。

## 数据和第三方资源

仓库不含个人提交材料、登录状态、运行密钥、实际招聘数据或视频原片。项目六附带经过地址替换的实验回放，方便直接对照故障过程。项目一的影片署名和许可见[素材说明](project1/README.md)，项目四的[字体](project4/frontend/assets/fonts/)和[背景实现](project4/docs/shader-background.md)、项目五的 [Apache ECharts](project5/frontend/js/vendor/ECHARTS-LICENSE.txt) 保留了各自的来源或许可说明。
