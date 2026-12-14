# Project 2 · 弱网 UDP 文件回传

实验室观测文件可直接从采集端传到接收端。丢包时重传，中断后根据接收端保存的进度继续。两端分别计算 SHA-256，接收端校验通过后发布完整文件。

## 浏览器使用

1. 双击 `Start-Web.cmd`，浏览器会打开 `http://127.0.0.1:8972/`。也可以运行 `py -3.11 -m udp_transfer web --open`。演示期间保持启动窗口运行。
2. 在「接收端」点「开始监听」，本机演示保留 UDP 端口 `49720`。如果桌面端正在监听此端口，先停止桌面接收端，或同时更改页面的发送与接收端口。
3. 在「发送端」选择或拖入文件，点「开始发送」。页面显示确认进度、累计 ACK、模拟丢包、超时重传、吞吐量和 SHA-256。校验成功后可在接收端下载。
4. 发送中点「暂停」，再点「恢复发送」。刷新页面或重启服务后，仍可继续已选文件。重启后先按原地址和端口重新监听，再恢复发送。
5. 点「历史记录与日志」可按会话回看时间、累计重传、完成轮耗时与校验结果。点某个会话后可切换发送端或接收端日志、逐页查看原始记录。取消「只显示当前会话」会显示该日志文件内的全部记录。实时「分片事件」下方可直接打开当前日志。

在发送端把「RTO 模式」切到「自适应」，再开始或恢复发送。发送端先用「初始 RTO」，收到可用于估算 RTT 的 ACK 后会更新「当前 RTO」。可在原始日志查找 `rto_update`。桌面发送窗口可勾选「自适应 RTO」，命令行可追加 `--adaptive-rto`。

网页「滑动窗口」用分片格显示累计 ACK 附近的发送、缓存、丢弃、重传与确认状态，亮框标记下一片待确认的序号。「弱网观测」按本轮传输统计故障，并绘制实测 RTO 和平滑 RTT。两端在不同电脑时，对端专有的本地事件可在对应电脑的网页查看。

浏览器通过本机 HTTP 管理 Python 进程，文件在两个传输端之间仍通过 UDP 分片发送。网页服务仅绑定 `127.0.0.1`。跨设备时各自启动本地页面，接收电脑选「局域网」监听，发送电脑填写接收电脑的局域网 IPv4 地址。本次网页验证使用本机回环。

网页选中的文件、本地接收结果和断点日志放在 `.web-data`。已选源文件会保留一份本地副本供恢复使用，接收结果在 `.web-data/received`。可用 `--data-dir` 更换存放目录，用 `--port` 更换浏览器页面端口。

历史记录直接读取当前存放目录下的 `logs/*.jsonl`，同一会话暂停或重启后生成的多份日志会合并显示。原始日志可保留并在服务重启后回看。

更新源码后，先停止旧的网页服务，再运行 `Start-Web.cmd` 并刷新浏览器。服务启动时会加载同一版本的页面和接口。

## Windows 桌面使用

1. 双击 `Start-Receiver.cmd`。保持监听地址 `127.0.0.1` 和端口 `49720`，选择保存目录，点击「开始监听」。
2. 双击 `Start-Sender.cmd`。保持相同的目标地址和端口，选择 `samples/observations.txt`，点击「开始发送」。
3. 两端显示 SHA-256 一致后，在接收目录查看成品。文件同名时，接收端分配新名称并显示它。
4. 演示暂停时，选一个稍大的文件，将发送窗口设为 `4`、基础延迟设为 `40 ms`。在进度条中途点击「暂停发送」。用相同文件、目标和工作目录点「恢复发送」，也可以关闭后重新打开发送窗口再恢复。

启动器依次查找项目 `.venv`、Python 3.11 启动器和原课程工作区的本地运行时。另一台电脑可使用带 Tkinter 的 Python 3.11。跨设备时，接收端可监听 `0.0.0.0`，发送端填写接收电脑的局域网 IPv4 地址，接收电脑需允许该 UDP 端口。本次验收使用 Windows 本机回环。

Windows 短暂占用续传记录时，接收端会重试保存。如果旧窗口已显示「拒绝访问」，关闭并重新打开两端。接收端使用原保存目录和端口，发送端重新选择原文件后点「恢复发送」。

## 命令行和实测脚本

在 `project2` 目录分别打开两个 PowerShell 窗口，先启动接收端，再启动发送端。

```powershell
py -3.11 -m udp_transfer receive --output received --log logs/live/receiver.jsonl
```

```powershell
py -3.11 -m udp_transfer send --file samples/observations.txt --window 16 --rto-ms 300 --log logs/live/sender.jsonl
```

发送端追加 `--loss 3 --delay-ms 12 --reorder 12 --duplicate 8 --seed 292` 可启用内置弱网模拟。各概率为百分比，延迟为单向毫秒。终止发送后，重跑相同命令并追加 `--resume`。`.send-state` 记住会话 ID，接收目录的 `.udp-transfer` 保留临时文件和已确认位置。保留原文件、地址、工作目录和接收目录即可恢复。

需要控制某个包时，先启动接收端，然后独立运行注入器。例如下面的配置丢弃序号 0 的前三个 DATA 包。

```powershell
py -3.11 -m udp_transfer proxy --port 49721 --target-port 49720 --drop up:DATA:0:3 --log logs/live/proxy.jsonl
py -3.11 -m udp_transfer send --file samples/observations.txt --via-port 49721 --log logs/live/scripted-send.jsonl
```

自动测试和三组弱网对照可在项目目录运行。依赖文件用于安装测试工具，传输和窗口只使用 Python 标准库。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe experiment.py
```

实验脚本生成 512 KiB 测试文件，启动独立的发送、接收和注入进程，实测无故障基线、三个窗口参数和一次进程终止后续传。默认在 `logs/experiment-*` 生成 CSV、JSONL 和 Markdown 报告。协议细节见[协议说明](docs/protocol.md)。

## 实现范围

- IPv4 UDP，单文件上限 8 GiB，接收窗口支持 1–64 片。默认固定 RTO，使用累计 ACK。实验材料包含 2 MiB 自动测试和 512 KiB 对照实验。
- 适用于实验室或本机可信环境。SHA-256 用于完整性校验。传输不提供加密或身份认证。
- 多次发送使用不同会话。暂停或中断的临时文件会保留，便于续传。请在接收端停止后清理确实不再需要的临时数据。
