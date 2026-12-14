"""Real HTTP concurrency/fault experiments; playback QoE here is a documented buffer model."""
import asyncio
import csv
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import time
import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from run import start_services,stop_services

async def experiment(base,headers,children,out):
    rows=[];summaries=[]
    async with httpx.AsyncClient(base_url=base,trust_env=False,timeout=30) as c:
        async def post(path,body={}):
            r=await c.post(path,json=body,headers=headers);r.raise_for_status();return r.json()
        async def play(scenario,index,count=8,mode='normal'):
            sid=(await post('/api/sessions',{'content_id':'bbb-trouble'}))['session_id']
            buffer=0.;stalls=0;stall_seconds=0.;startup=0.;previous=None;switches=0;started=time.perf_counter();last_arrival=started
            try:
                for seq in range(count):
                    if index==0 and mode=='limited':
                        await post(f'/api/control/sessions/{sid}/limit',{'kbps':500 if 2<=seq<6 else 0})
                    if index==0 and mode=='node_killed' and seq==2:
                        children[0].terminate();children[0].wait(timeout=5)
                    begin=time.perf_counter()
                    async with c.stream('GET',f'/api/sessions/{sid}/segments/{seq}') as r:
                        r.raise_for_status();data=bytearray()
                        async for chunk in r.aiter_bytes(chunk_size=8192):
                            data.extend(chunk)
                            if index==0 and mode=='slow_read': await asyncio.sleep(.025)
                            if index==0 and mode=='disconnect' and seq==2:
                                row={'scenario':scenario,'client':index,'seq':seq,'disconnected':True,'session':sid}
                                rows.append(row)
                                with (out/'client-downloads.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(row)+'\n')
                                return
                    elapsed=time.perf_counter()-begin
                    assert hashlib.sha256(data).hexdigest()==r.headers['x-sha256']
                    arrival=time.perf_counter();gap=arrival-last_arrival;last_arrival=arrival
                    if seq==0: startup=arrival-started
                    elif gap>buffer: stalls+=1;stall_seconds+=gap-buffer
                    buffer=(0 if seq==0 else max(0,buffer-gap))+4
                    quality=r.headers['x-quality'];switches+=previous is not None and previous!=quality;previous=quality
                    feedback={'request_id':r.headers['x-request-id'],'bytes_received':len(data),'elapsed_ms':elapsed*1000,
                              'playback_seconds':min(64,max(0,time.perf_counter()-started-startup-stall_seconds)),
                              'buffer_seconds':buffer,'startup_ms':startup*1000,'stalls':stalls,'stall_ms':stall_seconds*1000}
                    await post(f'/api/sessions/{sid}/feedback',feedback)
                    row={'scenario':scenario,'client':index,'session':sid,'seq':seq,'quality':quality,
                         'node':r.headers['x-node'],'cache':r.headers['x-cache'],'bytes':len(data),
                         'elapsed_ms':elapsed*1000,'throughput_bps':len(data)*8/elapsed,
                         'startup_ms':startup*1000,'model_stalls':stalls,'model_stall_ms':stall_seconds*1000,'switches':switches}
                    rows.append(row)
                    with (out/'client-downloads.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(row)+'\n')
            finally: await c.delete(f'/api/sessions/{sid}')
        for scenario,n,mode in [('normal_1',1,'normal'),('normal_3',3,'normal'),('normal_5',5,'normal'),
                                  ('limited_3',3,'limited'),('slow_read_3',3,'slow_read'),
                                  ('disconnect_3',3,'disconnect'),('node_killed_3',3,'node_killed')]:
            await post('/api/control/cache/clear')
            before=time.perf_counter()
            await asyncio.gather(*(play(scenario,i,mode=mode) for i in range(n)))
            subset=[r for r in rows if r['scenario']==scenario and 'elapsed_ms' in r]
            times=sorted(r['elapsed_ms'] for r in subset)
            summary={'scenario':scenario,'clients':n,'segments':len(subset),'wall_seconds':time.perf_counter()-before,
                     'p50_ms':statistics.median(times),'p95_ms':times[math.ceil(len(times)*.95)-1],
                     'cache_hit_rate':sum(r['cache']=='HIT' for r in subset)/len(subset),
                     'mean_download_mbps':statistics.mean(r['throughput_bps'] for r in subset)/1e6,
                     'model_stalls':sum(max(r['model_stalls'] for r in subset if r['client']==i) for i in range(n)),
                     'nodes':','.join(sorted({r['node'] for r in subset}))}
            summaries.append(summary)
            print(json.dumps(summary),flush=True)
            expected=(n*8-6) if mode=='disconnect' else n*8
            assert len(subset)==expected,(scenario,len(subset),expected)
            if mode=='limited':
                own=[r for r in subset if r['client']==0]
                assert any(r['quality']=='high' for r in own) and any(r['seq']>=3 and r['quality']=='low' for r in own)
            if mode=='node_killed': assert children[0].poll() is not None
        (out/'summary.json').write_text(json.dumps(summaries,indent=2),encoding='utf-8')
        with (out/'summary.csv').open('w',newline='',encoding='utf-8-sig') as f:
            w=csv.DictWriter(f,fieldnames=summaries[0].keys());w.writeheader();w.writerows(summaries)
        per_client=[]
        for scenario in dict.fromkeys(r['scenario'] for r in rows):
            for client in sorted({r['client'] for r in rows if r['scenario']==scenario}):
                group=[r for r in rows if r['scenario']==scenario and r['client']==client and 'elapsed_ms' in r]
                times=sorted(r['elapsed_ms'] for r in group)
                per_client.append({'scenario':scenario,'client':client,'segments':len(group),'p50_ms':statistics.median(times),
                    'p95_ms':times[math.ceil(len(times)*.95)-1],
                    'qualities':','.join(sorted({r['quality'] for r in group})),
                    'model_stalls':max(r['model_stalls'] for r in group)})
        with (out/'per-client.csv').open('w',newline='',encoding='utf-8-sig') as f:
            w=csv.DictWriter(f,fieldnames=per_client[0]);w.writeheader();w.writerows(per_client)
        (out/'final-metrics.json').write_text(json.dumps((await c.get('/api/metrics')).json(),indent=2),encoding='utf-8')
        report=['# Project1 实测结果','',f'运行时间：{datetime.now().isoformat(timespec="seconds")}（本机时间）',
                '', '真实本机 HTTP；3 个独立服务进程。客户端从请求开始到完整读取分片测量时间，校验 SHA-256 后反馈。',
                'QoE 使用 4 秒分片的接收缓冲模型，不冒充浏览器解码/渲染测量；浏览器实际首播与卡顿在 live/proxy.jsonl 中另行记录。',
                '', '|场景|客户端|完整分片|p50 ms|p95 ms|缓存命中|模型卡顿|','|---|---:|---:|---:|---:|---:|---:|']
        for s in summaries: report.append(f"|{s['scenario']}|{s['clients']}|{s['segments']}|{s['p50_ms']:.1f}|{s['p95_ms']:.1f}|{s['cache_hit_rate']:.1%}|{s['model_stalls']}|")
        report+=['','## 口径与限制','- 每个场景开始清空代理缓存；缓存命中率按分片请求 HIT / 完整请求计算，COALESCED 单独记录。',
                 '- p95 使用最近秩 ceil(0.95 × N)；模型按相邻完整分片到达间隔消耗缓冲，包含反馈和控制开销。',
                 '- 下载速度是每分片吞吐量的算术均值，不等于端到端聚合吞吐量；原始字节和耗时可用于其他统计。',
                 '- 限速作用于客户端 0 的代理出口，500 Kbps；其他客户端未限速。慢读在客户端每读 8192 字节等待 25 ms。',
                 '- disconnect_3 在客户端 0 的第三片接收中途断开；其余两个客户端应各取得 8 片。',
                 '- node_killed_3 实际终止 node-a 子进程；其余请求应继续完成。',
                 '- 本机环回实验不代表互联网吞吐量；短片、OS 套接字缓冲与调度会影响结果。',
                 '- 模型未模拟解码耗时、音画同步和用户暂停；实机浏览器验证单独记录。']
        (out/'report.md').write_text('\n'.join(report),encoding='utf-8')

def main():
    out=ROOT/'logs'/('experiment-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
    out.mkdir(parents=True,exist_ok=True)
    children,token=start_services(18111,19211,19212,out)
    try: asyncio.run(experiment('http://127.0.0.1:18111',{'X-Admin-Token':token},children,out))
    finally: stop_services(children)
    print('Experiment complete: '+str(out),flush=True)

if __name__=='__main__':main()
