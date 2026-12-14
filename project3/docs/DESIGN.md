# Checode 设计与协议

## 业务与课程要求

场景是学生在提交 Python 课程项目之前检查代码与材料。用户可同时选择静态代码解析、提交包结构体检；协调器负责通信、持久状态和最终裁决，Worker 执行安全、可重试的纯文件分析。

对应 `Introduction(1).pptx` 的 Project3 与 `项目要求说明.md`：一个提交端、一个协调器、至少两个独立 Worker、两类处理、五种状态、查询取消下载、心跳续租、request_id、attempt 隔离、退出/丢回复/重启/取消故障实验。进度采用 2.5 秒 HTTP 轮询；SSE/WebSocket 是推荐/提高方向，本版未实现。

```mermaid
flowchart LR
  C[浏览器 A / B / C] -->|上传 ZIP、查询、取消| S[FastAPI 协调器 :8103]
  S --> D[(SQLite WAL)]
  S --> F[输入文件与不可变结果文件]
  A[Worker-A 独立进程] -->|领取、续租、上报| S
  B[Worker-B 独立进程] -->|领取、续租、上报| S
  A --> AP[受限分析子进程]
  B --> BP[受限分析子进程]
```

Worker 通过 HTTP 拉取任务与 ZIP，不依赖共享输入目录。可在其他电脑部署 Worker，并以环境变量 `CHECODE_WORKER_KEY` 提供已有节点密钥，`--url http://主机:8103 --label Worker-C` 指向协调器。所有 Worker 应使用同版本源代码与 Python 3.11。本次验收使用同一台电脑的独立进程，并未验证跨机器 Worker。

## 状态与租约

```mermaid
stateDiagram-v2
  [*] --> QUEUED: 提交事务成功
  QUEUED --> RUNNING: 领取 / attempt + 1
  RUNNING --> RUNNING: 有效租约心跳
  RUNNING --> QUEUED: 租约到期或可重试错误 / 未满3轮
  RUNNING --> SUCCEEDED: 有效轮次提交完整结果
  RUNNING --> FAILED: 不可重试错误或已满3轮
  QUEUED --> CANCELLED: 用户取消
  RUNNING --> CANCELLED: 用户取消
  SUCCEEDED --> [*]
  FAILED --> [*]
  CANCELLED --> [*]
```

心跳续租就是“我还在执行，请延长本轮任务归属的有效期”。正常租约 15 秒，每 5 秒心跳，每 1 秒扫描过期；时间由协调器判定，Worker 不用自己的时钟决定结果是否有效。每轮带 `worker + attempt + lease_token`，必须匹配当前任务且 `expires > now`，才可续租或提交。

领取、续租、到期、完成、取消使用 SQLite `BEGIN IMMEDIATE` 串行化写事务，避免两个 Worker 同时领取同一任务。领取回复丢失时，同一个 Worker 重试领取会得到原有效任务。Worker 重新启动产生新的随机实例编号，不能冒用上一实例的执行轮次。

网络恢复之前允许任务短暂重复计算。旧轮次即使晚一步算完，也会收到 409，不能修改当前结果。Worker 每轮处理限时 600 秒，失去执行资格或被取消时终止自己的分析子进程。默认每个 Worker 同时执行一个任务。队列按创建时间 FIFO，不是多用户公平调度。

## 两层幂等与结果唯一性

1. **请求幂等**：`requests` 主键为 `(owner, request_id)`。同 request_id 与同指纹返回旧 task_id；配置/内容变化返回 409。终态也保留此映射。
2. **内容去重**：指纹是 ZIP 字节 SHA-256、排序后的类型、排序后的规则、检查器版本的组合摘要。在同 owner 内，复用 QUEUED/RUNNING/SUCCEEDED。不同 ZIP 打包时间等会改变字节摘要，因此不做解包后语义去重；不同用户也不跨空间复用。
3. **执行资格隔离**：当前状态必须 RUNNING、worker/attempt/token 全匹配且未到期；即使扫描器还没执行，已经过期的结果也会被拒绝。
4. **完整结果发布**：先将序列化 JSON 写临时文件、flush/fsync，再原子替换为带 task_id、attempt、内容摘要的候选文件。最后在事务中验证租约并发布唯一 `result_path/result_hash` 索引。
5. **确认丢失**：同已成功轮次、同凭据、同结果摘要的完成请求返回 `accepted=true, duplicate=true`。其他迟到或不同内容返回 409。成功状态没有到 RUNNING 的迁移。
6. **取消竞争**：取消与完成抢同一数据库写锁。取消先提交则结果不再接受；完成先提交则取消返回 SUCCEEDED。终态不可被另一方覆盖。

因此每个任务最多一个已发布的成功结果，查询和下载只根据 SQLite 权威索引，且下载前复核结果摘要。临时文件或失效轮次的候选文件可能成为孤立文件，但不是第二个可下载结果。重新下载的包装数据包含最新时间线，可能增加 REUSED/RESULT_REJECTED 事件；权威报告内容摘要保持不变。

持久化覆盖普通进程退出/重启：重启后队列、请求映射、租约、轮次、终态和结果索引仍存在，过期任务重新入队。本版不承诺磁盘损坏、硬件断电、恶意篡改、永远无法恢复的网络下仍成功完成。若协调器和至少一个正确 Worker 最终可用、输入可处理且在重试预算内，则可到达成功终态；否则可能 FAILED 或由用户 CANCELLED。不能把“至少一次执行 + 至多一次结果发布”说成“代码只执行一次”。

## HTTP 协议

HTTP/1.1 在 TCP 上提供消息边界，服务端限制 Content-Length，并对上传实际字节数再计数。请求体为 JSON 或 ZIP 原始二进制，不是自行在 TCP 上以换行切包。JSON 使用 UTF-8。Bearer 凭据放 Authorization 头，不放 URL。

| 方法与路径 | 权限 | 输入 / 返回 |
|---|---|---|
| GET `/api/health` | 无 | service/version |
| POST `/api/session` | 无 | 建立工作空间，返回 token |
| GET `/api/me` | 用户 | 工作空间摘要 |
| POST `/api/tasks` | 用户 | query: request_id/name/types/rules；body: ZIP；返回 task_id/reused |
| GET `/api/requests/{request_id}` | 用户 | 已提交请求对应 task_id |
| GET `/api/tasks?state=` | 用户 | 最近 200 条任务，可筛选状态 |
| GET `/api/tasks/{id}` | 用户 | 任务、轮次记录与事件时间线 |
| POST `/api/tasks/{id}/cancel` | 用户 | 无 body；返回最终/取消状态 |
| GET `/api/tasks/{id}/report` | 用户 | `{task, report}` |
| GET `/api/tasks/{id}/download/{html或json}` | 用户 | 带附件头的报告 |
| GET `/api/tasks/{id}/download/repair` | 用户 | 按已验证的修改记录生成修正副本 ZIP |
| GET `/api/admin/overview` | 管理员 | 节点、最近 200 条全局任务 |
| POST `/internal/claim` | Worker | `{worker,label}`；返回 task/lease_seconds |
| POST `/internal/tasks/{id}/input` | Worker | 本轮凭据；返回 ZIP |
| POST `/internal/tasks/{id}/heartbeat` | Worker | 本轮凭据 + progress；返回 expires |
| POST `/internal/tasks/{id}/finish` | Worker | 本轮凭据 + result 或 error/retryable |

示例提交 query：`request_id=UUID&name=project.zip&types=code,package&rules=docs,readme,requirements,source,tests`。request_id 为 8～100 位字母数字、下划线或连字符。`types=code` 时 rules 归一为空。

内部本轮凭据示意（不是实际密钥）：

```json
{"worker":"Worker-A-instance","attempt":2,"token":"lease-secret","progress":{"stage":"代码静态检查","done":3,"total":8}}
```

完成回复：`{"accepted":true,"duplicate":false}`。无任务时 claim 返回 task=null；重试原领取不会增加轮次。任务字段 types/rules 在内部 claim 中为 JSON 字符串，由 Worker 解析；外部任务接口返回数组。

错误：401 无效凭据；404 不存在/不属于本人；409 状态冲突、失效租约、同 request_id 不同输入；411 缺少 Content-Length；413 超限；422 字段非法；429 活动任务过多；500 结果完整性异常。上传成功返回 task_id 仅代表入队，不代表检查成功。

## 数据字典

| 表 | 主要字段与用途 |
|---|---|
| users | token 主键（凭据 SHA-256）、created |
| requests | owner/request_id 联合主键，fingerprint，task_id |
| tasks | id，owner，fingerprint，name，input_hash/input_path，types/rules/version，state，attempt，worker/lease_token/expires，progress/error，result_path/result_hash，created/updated |
| workers | id，label，seen；空闲领取轮询也更新 seen |
| attempts | task_id/number 联合主键，worker，started/ended，outcome/reason |
| events | 自增 seq，task_id，at，attempt，kind，detail |

外部任务接口不返回 owner、fingerprint、lease_token 或本地文件路径。查询按用户隔离；管理接口独立授权。SQLite WAL + synchronous=FULL；单协调器、本地存储，不在共享网盘上并行运行多个协调器。

## 处理边界与扩展

ZIP 最大 2 GiB，最多 200000 条目录项、200000 个文件、展开总量 2 GiB；验证 CRC，拒绝绝对路径、路径穿越、反斜杠、符号链接、加密文件；不解压到文件系统，不递归处理内嵌 ZIP。单个 Python 源文件超过 2 MiB 列为跳过，不谎称通过。源文件按声明编码读取，语法标准为 Python 3.11。

包体检对 README、requirements.txt、Python 源码、docs、tests 判断存在性；不证明文档质量或测试通过。列出缓存/环境文件、同内容重复组和最大文件。AST 统计函数、异步函数、类、导入、行数及语法错误；不做运行正确性证明。

增加处理类型时，应同时修改服务端类型白名单、处理器路由、报告展示、前端选项、测试，并提升 VERSION，防止旧报告被误复用。后续可增加公平调度、节点能力匹配、SSE、保留策略与 HTTPS；当前不声称这些已经实现。
