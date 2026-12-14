# 实现接口（本轮固定）

## 数据存储 quiz.store.Store
同步线程安全API，由核心在工作线程调用，不在事件循环计算密码。
- `Store(path)` 自动建表、内置30题；不在构造时中断比赛。
- `create_user(username, nickname, password, role='player') -> dict`，返回id/username/nickname/role，不返回密码摘要。ID均为str。
- `authenticate(username,password) -> dict`。
- `list_questions(active_only=False,category=None) -> list[dict]`；`categories() -> list[str]`。
- `save_question(payload, question_id=None) -> dict`，编辑保留版本，不覆盖旧版本；payload含category,prompt,options(4个字符串),answer_index(0-3),explanation,active。
- `select_questions(category=None,count=10) -> list[dict]`，活动题随机不重复，不足报错。
- `create_match(match_id,room_id,mode,host_id,players,questions)`；players为用户dict列表；questions为版本快照。
- `finish_match(match_id,result) -> bool`，事务幂等，result见引擎结果。
- `mark_interrupted() -> int` 仅服务启动时调用。
- `history(user_id) -> dict`，summary含matches,wins,points,accuracy，matches为最近50场(含中断，统计仅已完成)。
- `match_detail(match_id) -> dict|None`，含match_id/status/players/questions/result；核心限制参与者/主持人/管理员访问，进行中的比赛不能查询带答案详情。
- `close()`。
错误抛`quiz.errors.AppError(code,message)`，共享文件由主代理创建。
题目dict含id,version,category,prompt,options,answer_index,explanation,active。

## 竞赛引擎 quiz.game.QuizMatch
纯内存、同步、单房间串行调用，无IO。
- `QuizMatch(match_id,mode,host_id,players,questions,now,question_seconds=45,answer_seconds=8,reveal_seconds=3)`；players为user_id字符串列表；创建即第一题开放。
- 属性`status`为RUNNING/COMPLETED/INTERRUPTED，`match_id`。
- `command(action,user_id,payload,now) -> bool`；action为BUZZ/ANSWER/NEXT；payload含round_id及ANSWER的answer_index。
- `tick(now,online_users,host_disconnected_at=None) -> bool`；online_users为当前房间在线参赛者集合；人工主持人掉线60秒后中断；普通全掉线留恢复机会，全部显式离开由remove_player处理。
- `remove_player(user_id,now) -> bool`（显式离房退出失去资格；全部离开中断，人工主持退出中断）。
- `interrupt(reason) -> bool`；`public(now,user_id) -> dict`；`result() -> dict`。
public固定：match_id,mode,status,round_id,round_index(1起),total_questions,phase(BUZZ_OPEN/ANSWERING/REVEAL),question{prompt,options,category},holder_id,eligible(用户ID列表),remaining_ms,answer_remaining_ms,scores(dict[user_id,int]),last_result(仅REVEAL含answer_index/explanation/winner_id/reason),players(list[str])。
result固定：status,reason,players(list[{user_id,score,correct,attempts,rank,winner}]),rounds(list[题结果与作答记录])。未完成也可快照但不计长期统计。
不得在非REVEAL公开答案、解释或未来题目；本题45秒总截止优先，答错/获答超时仅当事人淘汰，然后重开。

## 网页/核心消息
WebSocket `/ws` 与TCP均使用JSON信封；TCP另加4字节长度头。
请求：`{version:1,type:'LOGIN',request_id:uuid,payload:{...}}`。
登录后另含`session_id,seq`递增(首次1)，RESUME使用payload.token，不需旧session_id。
响应：`{type:'RESPONSE',request_id,ok:true,data:...}`或`ok:false,error:{code,message}`。
事件：`{type:'EVENT',event:'STATE'|'CHAT'|'WHISPER'|'LOBBY',event_id,room_id,state_version,data}`。
心跳：服务端`{type:'PING',nonce}`，网页回复`{version:1,type:'PONG',request_id:uuid,payload:{nonce}}`，网关不得代答。
LOGIN payload username,password；REGISTER username,nickname,password仅注册不自动登录。
LOGIN/RESUME data为`{user,session_id,token,next_seq,state}`，state结构见下。
GET_STATE返回state；LIST_ROOMS返回`{rooms,categories}`；LIST_USERS返回`{users}`。
CREATE_ROOM {name,mode:'manual'|'auto',category:''}返回state并进入；JOIN_ROOM {room_id}、LEAVE_ROOM {}、CONFIG_ROOM {mode,category}返回state。
READY {ready:true|false}返回state，自动模式至少2名全部在线参赛候选准备即自动开始；START {}人工仅房主，至少2玩家不含主持人。
NEXT {round_id}；BUZZ {round_id}；ANSWER {round_id,answer_index}返回state。
CHAT {text}；WHISPER {user_id,text}返回{sent:true}；事件data为{id,user_id,nickname,text,created_at,to_user_id?}。
HISTORY {}返回存储history；MATCH_DETAIL {match_id}返回详情。
ADMIN_QUESTIONS {}返回{questions,categories}；ADMIN_SAVE_QUESTION {question_id?,category,prompt,options,answer_index,explanation,active}；ADMIN_REPORTS {}返回真实实验报告索引/汇总，无运行则空。
LOGOUT {}成功后关闭连接，清除恢复令牌。
未知消息返回UNKNOWN_TYPE保持连接。服务端绝不采信payload的身份/分数/角色。

state：`{user,room:null|{id,name,mode,category,host_id,members:[{id,nickname,online,ready}],chat:[],match:null|public,version},rooms:[{id,name,mode,category,host_id,count,status}],categories,server_time}`。
收到STATE时更新当前room，LOBBY仅更新rooms；GET_STATE可主动同步。server_time为Unix毫秒，public.remaining_ms以发包时计算用于客户端显示。

## 前端所有权
frontend目录由前端代理维护，vanilla ES modules，所有用户文案中文，不放虚假统计。使用`textContent`渲染用户内容。资源本地可用。
