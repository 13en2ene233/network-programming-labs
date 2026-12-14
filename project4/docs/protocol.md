# 协议、状态与数据说明

## 通信链路

```mermaid
flowchart LR
  Browser[网页] -->|WebSocket JSON| Gateway[网关]
  Gateway -->|每用户独立TCP| Core[TCP核心]
  Bot[机器人/命令行] -->|4字节长度+JSON| Core
  Core --> Game[房间与竞赛状态机]
  Core --> DB[SQLite事务存储]
  Core --> Log[JSONL原始日志]
```

TCP帧：4字节无符号大端长度 N，随后 N 个 UTF-8 字节。正文1—65536字节，不含头部。使用 `readexactly` 循环处理完整帧，不依赖一次读取对应一条消息。首字节收到后头部和正文共用5秒完成期限；空闲连接由心跳和登录期限处理。

消息信封示例：

```json
{"version":1,"type":"CHAT","request_id":"唯一请求编号","session_id":"登录后获得","seq":3,"payload":{"text":"你好"}}
```

响应 `type=RESPONSE`，关联 `request_id`；成功为 `ok=true,data`，失败为 `ok=false,error:{code,message}`。状态事件 `type=EVENT,event=STATE` 的 data 是完整用户状态，带 room/version 和服务端剩余时间。聊天和私信分别为 CHAT、WHISPER 事件。LOBBY 事件更新房间列表。所有用户输入按文本显示。

## 消息类别

| 类别 | type与主要载荷 |
|---|---|
| 账号 | REGISTER(username,nickname,password)、LOGIN(username,password)、RESUME(token)、LOGOUT |
| 健康 | 服务端 PING(nonce)，客户端 PONG 的 payload.nonce 原样回传 |
| 查询 | GET_STATE、LIST_ROOMS、LIST_USERS |
| 房间 | CREATE_ROOM(name,mode,category)、JOIN_ROOM(room_id)、LEAVE_ROOM、CONFIG_ROOM(mode,category) |
| 比赛 | READY(ready)、START、BUZZ(round_id)、ANSWER(round_id,answer_index)、NEXT(round_id) |
| 通信 | CHAT(text)、WHISPER(user_id,text) |
| 历史 | HISTORY、MATCH_DETAIL(match_id,offset,limit) |
| 管理 | ADMIN_QUESTIONS(offset,limit)、ADMIN_SAVE_QUESTION、ADMIN_REPORTS |

mode 为 manual/auto，选项下标0—3。所有身份由连接绑定账号取得，载荷中的角色、得分、发送者无效。正确答案只在结算后广播，非管理员无法查询题库，进行中复盘接口拒绝所有角色查看答案快照。

## 请求去重与重连

登录返回 `user,session_id,token,next_seq,state`。业务请求使用严格增长的整数seq及唯一request_id。同会话、同编号、同序号、同规范载荷重发时直接返回原响应，不重复执行。编号或仍缓存的序号冲突返回 REQUEST_CONFLICT，已经淘汰的旧序号返回 STALE_REQUEST。

每会话最多缓存256项且不超过1 MiB响应数据，恢复窗口60秒内保留；过期会话不能再次恢复。比赛和题目编号、资格及数据库唯一约束继续提供业务层防重复保护。缓存中的是服务端已执行结果，不以客户端是否收到作为执行条件。

意外掉线清除在线连接、保留暂离成员；持恢复令牌重连绑定新connection_id。旧连接的清理必须确认仍持有绑定，不能删除新连接。新建登录不会冒用旧昵称恢复。所有会话恢复到期、主动离房或退出均触发对应比赛资格清理。

## 心跳、背压和资源上限

5秒心跳，15秒没有有效PONG断开；未登录10秒断开。网关不代答浏览器心跳，一侧结束会取消另一侧并关闭TCP。

每TCP连接独立队列：最多128帧、累计256 KiB，写入超时3秒，传输层缓冲亦受限。广播只非阻塞入队；慢端达到上限按 queue_overflow/write_timeout 断开，日志保留队列峰值。正常客户端不等待慢客户端 drain。

WebSocket发送也受3秒期限限制；不提前无限读取TCP，服务器WebSocket队列8项。默认每连接每秒最多30条请求（心跳除外），最多150连接、30房间、每房20成员。长题库列表和复盘分页按编码字节预算缩小；状态快照必要时裁剪旧聊天记录，保留当前题与权限信息。

## 比赛状态机

```mermaid
stateDiagram-v2
  [*] --> WAITING
  WAITING --> RUNNING: 人工开始/自动全员准备
  RUNNING --> COMPLETED: 十题完成并结算
  RUNNING --> INTERRUPTED: 主持退出/恢复到期/全部离开/服务停止
  COMPLETED --> RUNNING: 再次开赛
  INTERRUPTED --> RUNNING: 再次开赛
```

```mermaid
stateDiagram-v2
  [*] --> BUZZ_OPEN
  BUZZ_OPEN --> ANSWERING: 首个有效抢答
  ANSWERING --> BUZZ_OPEN: 答错/超时且有人有资格
  ANSWERING --> REVEAL: 答对/无人有资格/总时限到
  BUZZ_OPEN --> REVEAL: 无人有资格/总时限到
  REVEAL --> BUZZ_OPEN: 主持下一题/自动3秒
```

服务器在处理命令前推进到期状态，使用 `now >= deadline` 拒绝迟到请求，获答期限取“抢到后8秒”和“本题45秒截止”的较早者。持久化开局快照后才启动第一题计时。房间状态修改串行执行，历史等只读查询不持有房间状态锁。

人工主持离线不改变当前题计时，之后等待恢复；60秒后中断。自动模式房主是普通参赛者，房主显式离开将房间管理权转移，服务器继续主持。意外掉线保留恢复机会；全部显式离开则中断。

## 数据表与事务

| 表 | 关键约束与用途 |
|---|---|
| users | UUID主键，用户名和规范昵称唯一，Argon2id摘要，player/admin角色 |
| question_versions | (question_id,version)联合主键，编辑追加版本 |
| matches | match_id唯一，开局题目及玩家快照，RUNNING/COMPLETED/INTERRUPTED |
| match_players | (match_id,user_id)唯一，分数、正确数、尝试数、排名与胜者 |

SQLite启用外键与WAL。已完成状态、全部玩家成绩和结果JSON在同一事务提交；重复完成调用不再更新。长期统计从 COMPLETED 记录计算，中断局不计。重启只处理残留 RUNNING，不改变已完成记录。

## 错误及日志定位

常见错误：AUTH_REQUIRED、SESSION_ACTIVE、INVALID_SESSION、USERNAME_TAKEN、NICKNAME_TAKEN、ROOM_NOT_FOUND、FORBIDDEN、HOST_ONLY、NOT_ELIGIBLE、ALREADY_BUZZED、STALE_ROUND、REQUEST_CONFLICT、STALE_REQUEST、RATE_LIMIT。

非法长度、JSON和半包超时终止对应连接；格式正确的未知消息返回 UNKNOWN_TYPE，连接继续可用。日志使用 connection_id/session_id/user_id/room_id/request_id/match_id 关联。原始聊天日志记录消息ID和预期收件人，不保存账号密码或恢复令牌。
