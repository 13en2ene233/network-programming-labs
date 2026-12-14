# 协议、状态与算法

## 通信结构

浏览器 / Python 实验客户端 → HTTP 代理 → HTTP 节点 A 或 B。两个内容节点是独立进程与独立目录。代理校验完整分片后再发送，保证中途回源失败时可以安全切换副本。浏览器不直连内容节点。

所有 API 错误采用 HTTP 状态码及 `{"detail":"错误码: 原因"}`，输入结构不合法由 Pydantic 返回 422 字段说明。请求正文禁止多余字段、NaN、无穷值。浏览器与服务同源，无需 CORS。完整 OpenAPI 见 `/docs`。

|接口|输入 / 结果|
|---|---|
|GET /api/catalog|本地可播放片段目录、授权及双码率清单|
|GET /api/content/{id}|单个内容清单；不存在返回 404|
|GET /api/sources|多平台官方跳转入口及 official_link 类型|
|POST /api/sessions|`content_id` → 随机会话 ID 和清单，201；上限 64|
|GET /api/sessions/{sid}|独立进度、码率估计、限速和 QoE|
|GET /api/sessions/{sid}/segments/{seq}|代理按会话状态选择码率并返回二进制分片|
|GET /api/sessions/{sid}/init/{quality}|对应码率初始化片段，经代理缓存和回源|
|POST /api/sessions/{sid}/feedback|分片接收实测数据，推进序号和 ABR|
|POST /api/sessions/{sid}/playback|实际播放位置、首播、卡顿和结束回报；不改变 ABR|
|POST /api/sessions/{sid}/cancel|清理已结束但未反馈的请求，允许重取当前片段|
|DELETE /api/sessions/{sid}|关闭会话并记录最终状态|
|GET /api/metrics|节点、缓存、会话、近期事件|
|GET /health|服务角色与健康状态|

分片响应头：`X-Request-ID`、`X-Quality`、`X-Node`、`X-Cache`、`X-SHA256`、`Content-Length`。`X-Cache` 为 HIT、MISS 或 COALESCED。缓存中的节点表示最初提供该内容的节点，并不表示缓存命中时还访问了它。

节点接口 `GET /media/{content}/{quality}/{file}` 只允许清单中已知文件，避免任意路径访问。代理角色不提供此直出接口。

## 会话状态

```mermaid
stateDiagram-v2
    [*] --> READY: 创建会话
    READY --> FETCHING: 请求期望序号
    FETCHING --> SENDING: 缓存命中或回源完成
    FETCHING --> READY: 所有源站失败
    SENDING --> WAIT_FEEDBACK: 完整发送
    SENDING --> READY: 断开或发送超时
    WAIT_FEEDBACK --> READY: 校验反馈并推进序号
    WAIT_FEEDBACK --> READY: 取消当前请求，不推进
    READY --> CLOSED: 关闭或120秒不活跃
    WAIT_FEEDBACK --> CLOSED: 关闭或120秒不活跃
    CLOSED --> [*]
```

每个会话只允许一个正在发送或等待反馈的分片；并发重复请求返回 409。序号不符合 `next_seq` 返回 409，范围之外返回 404。当前分片完整接收后，客户端提交匹配请求 ID、精确字节数、下载耗时、播放/缓冲位置和 QoE。重复反馈只返回当前状态，不能再次推进进度或改变估计；最近 64 个已确认 ID 用于去重。

关闭会话使流在下一个块检查时退出；断线触发生成器清理。浏览器定期播放回报维持会话；闲置未关闭会话在 120 秒后回收。最多保留 200 份最近会话摘要、160 条最近事件；完整日志追加写入文件。

## 自适应码率

- 创建会话可传 `quality_mode: auto|low|high`，默认 auto。带本机控制令牌的 `POST /api/control/sessions/{sid}/quality` 接受 `{ "mode": "auto|low|high" }`。固定档位不受吞吐反馈覆盖；切回 auto 清零升档票数并先使用低档。已发起的分片不改写，后续请求使用新设置。模式变更记录 quality_mode 事件，会话指标包含 quality_mode 字段。
- 样本：`bytes_received × 8 / download_seconds`，计时从客户端发起请求到完整读完响应，包含首字节等待。
- 初始低档。第一个样本直接初始化；后续 `estimate = 0.65 × sample + 0.35 × old_estimate`。
- 高档门槛按视频+音频标称带宽计算。`min(sample, estimate) × 0.75` 达不到高档带宽则立即选择低档并清零升档票数。
- 连续两个合格样本后升高档，减小反复切换。每个会话单独维护估计、票数、码率和切换次数。
- 缓存命中仍测量代理到客户端的下载时间；源站请求时间仅用于源站日志，不代替客户端吞吐量。
- 当前显示画质对应最近下载分片；播放器实际渲染可能仍在消费之前缓冲的低档片段。

## 缓存、并发与故障

- LRU 内存缓存上限 16 MiB，以 `(content_id, quality, filename)` 为键；条目含完整字节和原始节点。超限淘汰最久未使用条目。
- 同分片未完成请求合并到一个异步任务，等待者取消不终止其他人的共享回源；异常任务不留在任务表。
- 最多 32 个不同分片回源任务，16 个实际回源槽位；单片最大 4 MiB；客户端读取回源时也检查上限和 SHA-256。
- 健康检查每秒一次，单次 0.8 秒超时；成功与失败变化都记日志。
- 默认选择健康节点中在途请求最少者，同负载时轮换；另提供轮询策略。
- 每个请求对候选节点最多尝试一次，两节点最多两次；回源 HTTP 超时 2 秒、总读取上限 3 秒。HTTP 错误、超时、长度/摘要错误触发备用节点。
- 所有节点不可用时，缓存中仍有的内容可继续提供；冷缓存明确返回 503，不能伪装成功。
- 每会话以 8192 字节块独立发送，可在代理出口真实节流。ASGI 每次发送等待上限 10 秒，阻塞后关闭生成器；不会持有全局发送锁。

## 控制接口

`GET /api/control-token` 只向本机且 Host 为 localhost/127.0.0.1/::1 的请求返回临时演示令牌。所有写控制需要 `X-Admin-Token`，拒绝跨源 Origin。

- `/api/control/nodes/{node-a|node-b}`：`enabled`、`delay_ms`，通过节点真实内部 HTTP 接口改变可用状态/延迟。
- `/api/control/sessions/{sid}/limit`：`kbps`，0 表示不限速。
- `/api/control/cache/clear`：无在途回源时清空缓存，防止旧请求重填造成误判。
- `/api/control/strategy`：`least_inflight` 或 `round_robin`。

这些是本机实验接口，不提供远程管理。实际节点进程退出后，启动器保留代理与另一节点，等待 2 秒后自动拉起故障节点；每个节点每 60 秒最多尝试重启 3 次。模拟停机不退出进程，必须点击恢复服务。启动器日志位于 logs/live/supervisor.jsonl；关闭请求文件为当前日志目录的 stop.request。

清空缓存同时重置命中、未命中、合并和淘汰计数。源站不开放代理 API。发送日志的 bytes 为实际成功写出的字节；中断记 499。吞吐量及耗时使用高精度单调计时器。

## 指标口径

- 下载延迟：客户端请求开始 → 最后一个字节读完，单位 ms；统计 p50/p95。
- 下载吞吐量：完整分片字节数 × 8 / 下载秒数。
- HIT 命中率：HIT / (HIT+MISS+COALESCED)，API 全局计数还包含 init 请求；实验表只统计媒体分片，两者分开。
- 首播：用户启动播放器 → 首次 playing。卡顿：首次 playing 之后的 waiting → 下一次 playing；主动暂停不计。
- 程序客户端采用显式缓冲模型，报告以 model_ 前缀区分，不等于实测视频解码体验。
- 日志时间为 UTC ISO8601；网页转换为本地时间。耗时使用单调时钟，不依赖系统时间跳变。
