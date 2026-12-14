# JobLens · 招聘岗位数据治理与可视化

从分页读取和失败重试开始，记录原始响应摘要，清洗薪资、地区和学历，按来源去重，最后通过 FastAPI 提供岗位搜索、图表和记录追溯。字段关系见[数据字典](docs/data-dictionary.md)。

## 先试离线流程

在 `project5` 目录打开 PowerShell。以下测试使用模拟 HTTP 响应和临时数据库，无需登录招聘网站或配置 MySQL。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q tests/test_ncss.py tests/test_mohrss_stage2.py tests/test_mohrss_formal.py
```

可以从 [test_ncss.py](tests/test_ncss.py) 的 `test_original_records_persist_and_trace` 看一页模拟数据如何入库并追溯。完整测试运行 `.\.venv\Scripts\python.exe -m pytest -q -rs`，其中一项会离线模拟 5,000 页、10 万条记录，耗时较长。

## 不装 MySQL 也能浏览模拟岗位

在项目目录执行下面两条命令，然后打开 [本地数据源](http://127.0.0.1:9000/browse)。这会生成一份可分页查询的虚构数据集，独立于分析网站。再次生成会覆盖这份本地示例文件。

```powershell
.\.venv\Scripts\python.exe scripts\generate_dataset.py --count 300
.\.venv\Scripts\python.exe -m uvicorn source_api.app:app --host 127.0.0.1 --port 9000
```

## 启动网站

准备本地 MySQL 8 和一个独立的实验库账号。首次初始化需要建库、建表权限。在 `project5` 目录运行以下命令，将示例配置复制为本机配置，填入数据库地址、用户名、密码和库名。请勿使用已有业务库。

```powershell
Copy-Item .env.example .env
notepad .env
.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

打开 [本机分析页](http://127.0.0.1:8001/)。也可以使用 `启动JobLens网站.bat` 和 `关闭JobLens网站.bat`。如需本地管理员，单独运行 `.\.venv\Scripts\python.exe scripts\create_admin.py`。

新建库的图表初始为空。离线测试的数据与网站数据库相互隔离。公开版本保留数据处理代码和模拟数据，不含真实岗位库、采集许可文件、专用浏览器配置和第三方浏览器读取组件。部分后台采集功能因此不可直接使用。只在有明确授权的范围内使用外部数据源。

浏览器适配代码参考 [eatmoreduck/boss-zhipin-scraper](https://github.com/eatmoreduck/boss-zhipin-scraper)（MIT）。依赖该本地组件的四项测试在缺少组件时跳过。图表使用 [Apache ECharts](frontend/js/vendor/ECHARTS-LICENSE.txt)。
