"""确定性学生构造数据；可用 --base-date 调整 90 天窗口。"""
import argparse
from copy import deepcopy
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random

CITIES = ['杭州', '宁波', '上海', '南京', '苏州', '无锡', '嘉兴', '绍兴', '温州', '合肥']
CATEGORIES = ['Python开发工程师', 'Java开发工程师', '前端开发工程师', '后端开发工程师',
              '网络工程师', '运维工程师', '测试工程师', '数据分析师', '算法工程师', '网络安全工程师']
SKILLS = ['Python', 'Java', 'C++', 'JavaScript', 'Vue', 'React', 'MySQL', 'Redis', 'Linux',
          'Docker', 'Kubernetes', 'Git', 'TCP/IP', 'HTTP', 'Nginx', 'Spring Boot', 'FastAPI',
          'Pandas', 'Wireshark', 'PyTorch']


def generate(count=50000, seed=20260910, base_date=date(2026, 9, 10)):
    rng = random.Random(seed)
    rows = []
    for i in range(count):
        lo = rng.randint(5, 32)
        title = rng.choice(CATEGORIES)
        row = dict(job_id=f'JOB{i + 1:08d}', title=title, job_category=title,
            company=f'{rng.choice(["星海", "云帆", "明川", "远山"])}科技{rng.randint(1, 500)}有限公司',
            city=rng.choice(CITIES) + rng.choice(['', '市', '市']), district='示范区',
            salary=f'{lo}K-{lo + rng.randint(2, 15)}K·{rng.choice([12, 13, 14])}薪',
            education=rng.choice(['本科及以上', '大专', '硕士及以上', '不限']),
            experience=rng.choice(['不限', '应届', '1年以内', '1-3年', '3-5年', '5年以上']),
            skills=rng.sample(SKILLS, rng.randint(2, 6)), description=f'参与{title}相关业务与系统建设。',
            publish_date=(base_date - timedelta(days=rng.randrange(90))).isoformat(),
            source='student_generated_job_dataset')
        # 确定性位置保证问题稳定出现，比例可重现且互不依赖随机偶然性。
        if i % 200 < 3:
            row.pop('salary')
        if i % 100 == 7:
            row.pop('education')
        if i % 100 == 9:
            row.pop('skills')
        if i % 20 == 11:
            row['skills'] = ['mysql'] + [s.lower() for s in row.get('skills', []) if s != 'MySQL']
        if i % 1000 in (21, 22, 23):
            row['salary'] = '30K-10K'
        if i % 1000 in (31, 32):
            row['salary'] = '500K-900K'
        if i % 1000 in (41, 42):
            row['publish_date'] = '2026-99-99'
        if i % 1000 == 51:
            row.pop('title')
        if i > 0 and i % 50 == 49:
            row = deepcopy(rows[i - 1])
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=50000)
    parser.add_argument('--seed', type=int, default=20260910)
    parser.add_argument('--base-date', type=date.fromisoformat, default=date(2026, 9, 10))
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'source_api/data/jobs.json')
    args = parser.parse_args()
    if args.count < 1:
        parser.error('count 必须大于 0')
    rows = generate(args.count, args.seed, args.base_date)
    payload = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(payload)
    print(json.dumps(dict(records=len(rows), unique_ids=len({r['job_id'] for r in rows}),
        sha256=hashlib.sha256(payload).hexdigest(), path=str(args.output)), ensure_ascii=False))


if __name__ == '__main__':
    main()
