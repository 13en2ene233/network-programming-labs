# JobLens 数据字典与处理规则

全部时间按 UTC 保存，API 中无时区后缀的数据库时间也代表 UTC。金额单位为人民币元/月；salary_months 是一年发薪月数，不乘入月薪统计。

## 关系图

```mermaid
erDiagram
    sources ||--o{ collection_runs : provides
    collection_runs ||--o{ raw_requests : contains
    raw_requests ||--o{ raw_records : contains
    collection_runs ||--o{ import_runs : imported
    raw_records ||--o{ data_quality_issues : audited
    sources ||--o{ jobs : owns
    raw_records ||--o{ jobs : originates
    jobs ||--o{ job_skills : needs
    skills ||--o{ job_skills : referenced
```

## 核心表

| 表 | 主键、关联与用途 |
|---|---|
| sources | id；name 唯一；保存来源标识、HTTP 地址和学生构造说明 |
| collection_runs | 字符串 id；source_id 外键；保存状态、开始/结束时间、页数、记录数、配置及最终错误 |
| raw_requests | id；collection_run_id 外键；(批次、页码、retry_count) 唯一，每次尝试各一条 |
| raw_records | id；raw_request_id 外键；ordinal 为页内零基位置；(请求、ordinal) 唯一；raw_json 未清洗，content_hash 为排序键 JSON 的 SHA-256 |
| jobs | id；(source_id, source_job_id) 唯一；raw_record_id 追溯正式岗位当前版本的原始记录；content_hash 比较清洗后语义内容 |
| skills | id；name 唯一，技能规范名称 |
| job_skills | (job_id, skill_id) 联合主键，两个外键保证多对多关系不重复 |
| data_quality_issues | id；raw_record_id 外键；(原始记录、字段、问题类型) 唯一，重导不重复增加同一质量事件 |
| import_runs | 字符串 id；collection_run_id 外键；保存新增、更新、跳过、拒绝、前后统计、质量汇总、状态和错误 |
| benchmark_runs | 字符串 id；保存实验状态，JSON 中保存实际 SQL、参数、EXPLAIN、20 次完整样本、环境和结果摘要 |

## raw_requests

request_url：完整实际请求 URL；collected_at：请求开始时间；http_status：未收到响应时为 NULL；elapsed_ms：本次网络请求及响应验证耗时，不含限速和重试等待；response_size：响应内容字节数；record_count：验证成功后的页内记录数。

response_hash 对成功响应实际保存字节计算 SHA-256；失败 HTTP 响应可保存摘要，但没有成功页面文件。raw_file_path 指向原始响应；ETL 不改写该文件。success 区分成功与失败；failure_reason 包括 timeout、rate_limited、http_503、connection_error、invalid_response 等；retry_count 从 0 开始，retry_exhausted 标记最后一次失败。

## jobs

| 字段 | 类型/语义 |
|---|---|
| source_job_id | 来源业务编号，字符串最多 100 字符 |
| title | 非空岗位标题，最多 200 字符 |
| job_category/company/city/district | 岗位类别、公司、城市、区县；清洗后结构化字段 |
| salary_min/salary_max | 月薪区间上下限，缺失或无法解析时 NULL |
| salary_months | 年发薪月数，无标注时 12；缺失或无法解析时 NULL |
| salary_valid | 仅有效区间为 true；所有薪资统计必须过滤此标记 |
| education/experience_level | 规范学历与经验类别 |
| description | 原岗位描述 |
| publish_date | 解析后的日期；非法日期 NULL |
| raw_record_id | 当前岗位内容的原始记录关联 |
| content_hash | 清洗内容 SHA-256，不包含 raw_record_id，因此同内容新批次不制造更新 |
| created_at/updated_at | 创建/实际更新 UTC 时间 |

## ETL 规则

- pandas nullable string 清洗城市、学历、岗位编号/标题；to_datetime 解析日期；逐记录薪资与技能规则返回质量事件。
- “杭州市”去掉末尾“市”；学历“本科及以上”变为“本科”；缺失学历“未知”。
- 技能按固定技能池不区分大小写映射并去重；缺失/错误类型技能记质量事件、保留岗位、技能为空。
- `15K-25K·13薪` 转为 15000/25000/13。薪资缺失保留岗位，值为 NULL；倒置、非正值、超过 100000 元/月、发薪月数不在 1–24 内均标异常，不参与薪资统计。区间倒置和极值保留数值作为诊断依据。
- 缺少 title/job_id 或长度超过数据库约束的记录拒绝正式入库；原始记录与质量事件始终保留。
- 同批次按页码、页内序号排列，重复 job_id 以第一条为候选，后续记录跳过。若第一条不合法，后面的重复仍不取代它。
- 正式数据按来源+岗位编号查重。清洗内容一致时跳过，原始关联不变；内容变化时更新岗位及技能关系并关联新原始记录。
- 本版本整个批次的正式岗位、技能和质量事件放在一个事务中，比逐岗位事务更严格；任意写入失败全部回滚。批次规模为 50000 时可接受，超大数据需分批事务与检查点。
- import_runs 的 skipped_count 同时包含源数据内重复和数据库中内容未变化记录。质量汇总中的 duplicate_records 只表示源数据内重复。
- 缺失/异常记录数按原始记录去重，各类可能重叠，不能直接相加当作原始总数。

## 统计与追溯

岗位计数包含无薪资记录。平均薪资为有效记录的 `(salary_min + salary_max) / 2` 平均值。薪资分组左闭右开：0–10K、10–15K、15–20K、20–30K、30K+；空分组补零。趋势只统计有效发布日期，不人为填补发布日期缺失的记录。一个岗位可以计入多个技能，TOP10 技能合计不等于岗位数。

salary_min 查询表示岗位区间下限不低于条件；salary_max 表示岗位区间上限不高于条件。图表点击薪资组使用月薪中点分组筛选，和图表统计同口径。所有查询复用条件构造器。

统计 evidence 中的 SQL、parameters 和 results 来自同一 SQLAlchemy 语句及其实际结果；没有用户 SQL 执行接口。岗位追溯返回 job → raw_record → raw_request → collection_run → source；下载响应前再次计算 SHA-256，篡改则返回 409。

## 状态与并发

采集：pending → running → completed / partial_failed / failed。第一页最终失败时总页数未知，整个批次 failed；后续个别页失败为 partial_failed。

导入及性能：running → completed / failed。MySQL GET_LOCK 使采集、导入、索引实验互斥；普通查询可以并发执行。单进程 FastAPI 重启后将遗留 running/pending 标为失败，保留已提交证据，不宣称自动续采或断点导入。

## 索引实验

固定 SQL：`SELECT * FROM jobs WHERE city = %(city)s AND salary_min >= %(salary_min)s`，参数杭州/15000。目标索引 `idx_jobs_city_salary(city,salary_min)`；实验仅移除/建立这个索引，不删除岗位或其他索引。

两阶段各预热 3 次、正式 20 次。记录完整读取结果的客户端耗时、均值/中位数/极值、EXPLAIN、结果行数和排序后的 ID 摘要。两阶段结果不一致则失败。DDL 不可事务回滚，若原先有该索引，异常清理时尝试恢复；成功后保留索引。

查询不含 salary_valid 条件，刻意保持任务书示例原样，所以基准结果可能包含异常薪资。它用于索引对比，不作为薪资统计依据。
