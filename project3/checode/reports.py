"""Self-contained readable report with escaped project content and embedded audit."""
import html
import json
from .verdict import summarize


def render_report(data):
    e = lambda value: html.escape(str(value))
    task, report = data['task'], data['report']
    title = e(task['name'])
    verdict = task.get('verdict') or summarize(report)
    labels = {'pass':'检查通过','fail':'检查未通过','incomplete':'检查不完整'}
    conclusion = '<section><h2>'+labels[verdict['status']]+'</h2>'+''.join(
        '<p><strong>'+e(item['label'])+'：'+labels[item['status']]+'</strong><br>'+e(item['detail'])+'</p>' for item in verdict['items'])+'</section>'
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>Checode 检查报告</title><style>body{max-width:1050px;margin:45px auto;padding:20px;font:14px/1.8 system-ui;background:#faf9f6;color:#252820}h1{font-size:32px}h2{margin-top:35px;font-size:20px}table{border-collapse:collapse;width:100%;background:#fffdf8}td,th{text-align:left;padding:12px;border-bottom:1px solid #ddd;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eeeae0;padding:20px;font-size:11px}.meta{font-size:12px;color:#888270;overflow-wrap:anywhere}.issue{color:#98553e}.ok{color:#59704f}@media print{body{margin:0}details{display:block}}</style>',
             f'<h1>Checode · {title}</h1>'+conclusion+'<p>结论仅针对所选静态检查和材料规则，不证明程序运行正确；重复文件和缓存为整理建议。</p>',
             f'<div class="meta">任务编号：{e(task["id"])}<br>输入 SHA-256：{e(task["input_hash"])}<br>执行节点：{e(task["worker"])} · 第 {task["attempt"]} 轮<br>检查器：{e(task["version"])}</div>']
    if 'file_count' in report:
        parts.append(f'<p>{report["file_count"]} 个文件 · {report["total_bytes"]:,} 字节 · 根目录 {e(report["project_root"])}</p>')
    code = report.get('code')
    if code:
        if code.get('repairs'):
            parts.append(f'<h2>已验证的修正副本 · {len(code["repairs"])} 个文件</h2><p>可在任务详情下载修正文件 ZIP。原始检查结论保留。</p><ul>')
            for edit in code['repairs']:
                parts.append(f'<li>{e(edit["path"])} · 第 {edit["line"]} 行，第 {edit["column"]} 列补冒号</li>')
            parts.append('</ul>')
        parts.append(f'<h2>代码静态检查</h2><p>{code["file_count"]} 个 Python 文件，{code["lines"]} 行，{code["issue_count"]} 项问题或未检查项。</p><table><tr><th>文件</th><th>检查结果</th></tr>')
        for file in code['files']:
            issues = '<br>'.join(e(f"{issue['kind']} 第 {issue.get('line') or '—'} 行：{issue['message']}") for issue in file['issues'])
            parts.append(f'<tr><td>{e(file["path"])}</td><td class="{"issue" if issues else "ok"}">{issues or "语法解析通过"}<br>{file["lines"]} 行 / {file["classes"]} 类 / {file["functions"]} 函数 / {file["async_functions"]} 异步函数<br>导入：{e(", ".join(file["imports"]) or "无")}</td></tr>')
        parts.append('</table>')
    package = report.get('package')
    if package:
        labels={'readme':'README','requirements':'requirements.txt','source':'Python 源码','docs':'docs 文档','tests':'自动测试'}
        parts.append('<h2>提交包体检</h2><table><tr><th>本次选定材料</th><th>结果</th></tr>')
        for check in package['checks']:
            parts.append(f'<tr><td>{labels[check["rule"]]}</td><td>{"已找到" if check["present"] else "缺失"}</td></tr>')
        parts.append('</table><h3>建议排除的文件</h3><pre>'+e('\n'.join(package['unnecessary']) or '无')+'</pre>')
        parts.append('<h3>重复内容分组</h3><pre>'+e('\n\n'.join('\n'.join(group) for group in package['duplicates']) or '无')+'</pre>')
        parts.append('<h3>最大的文件</h3><table><tr><th>文件</th><th>字节</th></tr>')
        for file in package['largest']:
            parts.append(f'<tr><td>{e(file["path"])}</td><td>{file["size"]}</td></tr>')
        parts.append('</table>')
    parts.append('<h2>执行与结果审计</h2><p>静态解析不运行上传代码，不证明业务逻辑或运行结果正确。以下原始记录包含规则快照、执行轮次、事件和结果摘要。</p><details><summary>展开完整 JSON 记录</summary><pre>'+e(json.dumps(data,indent=2,ensure_ascii=False))+'</pre></details></html>')
    return ''.join(parts)
