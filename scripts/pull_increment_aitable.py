#!/usr/bin/env python3
"""采购增量识别：从钉钉多维表拉取当前状态，落成本地只读快照。

用法：
  uv run python scripts/pull_increment_aitable.py
  uv run python scripts/pull_increment_aitable.py --month 2026-10
  uv run python scripts/pull_increment_aitable.py --month 2026-10 --csv
  uv run python scripts/pull_increment_aitable.py --out outputs/increment_aitable.json

说明：
  - 只读，不写多维表；任务状态、负责人以表内当前值为准；
  - 全表拉取默认输出 outputs/increment_aitable_snapshot.json，指定月份输出 outputs/increment_aitable_<YYYY-MM>.json；
  - 负责人按 userId 解析为姓名，解析不到时保留 userId，不阻断快照。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
from collections import Counter, OrderedDict
from datetime import datetime
from pathlib import Path

from paths import OUTPUTS_ROOT, TIMEZONE

BASE_ID = '14lgGw3P8vvePdElTn1v0p3A85daZ90D'
BASE_NAME = '降本识别'
TABLE_ID = 'qzEedcw'
TABLE_NAME = '采购增量识别'
VIEW_ID = 'N0XUl5q'
SNAPSHOT_VERSION = 1

TEXT_FIELDS = ('业务结束月', '物料编码', '物料名称', '规格', '主单位', '五级分类', '核心供应商名称')
SELECT_FIELDS = ('谈判优先级', '任务状态')
NUMBER_FIELDS = ('最近12个月采购净量', '最近12个月含税金额万', '核心供应商含税金额万',
                 '采购量趋势指数', '连续增长月数', '最近1个月环比增长率%',
                 '单一供应商供货占比%', '最近3个月采购量占比%')
USER_FIELD = '采购负责人'
FIELDS = ('业务结束月', '物料编码', '物料名称', '规格', '主单位', '五级分类', '核心供应商名称',
          '谈判优先级', '任务状态', '采购负责人', *NUMBER_FIELDS)
CSV_COLUMNS = ('记录ID', *FIELDS, '负责人userId')


def dws_bin() -> str:
    found = shutil.which('dws')
    if found:
        return found
    fallback = Path.home() / '.workbuddy' / 'binaries' / 'node' / 'cli-connector-packages' / 'bin' / 'dws'
    if fallback.exists():
        return str(fallback)
    raise SystemExit('找不到 dws 命令，无法读取钉钉多维表')


def parse_json(text: str) -> dict | None:
    start = (text or '').find('{')
    if start < 0:
        return None
    try:
        return json.loads(text[start:])
    except json.JSONDecodeError:
        return None


def dws(args: list[str], timeout: int = 180) -> dict:
    result = subprocess.run([dws_bin(), 'aitable'] + args + ['--format', 'json'],
                            capture_output=True, text=True, timeout=timeout)
    payload = parse_json(result.stdout) or parse_json(result.stderr)
    if payload is None:
        raise SystemExit(f'dws 输出不可解析：{result.stdout[:300]} | {result.stderr[:300]}')
    if payload.get('error'):
        raise SystemExit(f'dws 调用失败：{json.dumps(payload["error"], ensure_ascii=False)[:500]}')
    if not payload.get('success') and 'data' not in payload:
        raise SystemExit(f'dws 返回异常：{json.dumps(payload, ensure_ascii=False)[:500]}')
    return payload.get('data') or {}


def field_ids() -> dict[str, str]:
    """按字段名称解析 fieldId；缺字段直接停止。"""
    fields = dws(['field', 'get', '--base-id', BASE_ID, '--table-id', TABLE_ID])['fields']
    by_name = {item['fieldName']: item['fieldId'] for item in fields}
    missing = [name for name in FIELDS if name not in by_name]
    if missing:
        raise SystemExit(f'多维表缺少字段：{missing}')
    return {name: by_name[name] for name in FIELDS}


def owner_names(user_ids: list[str]) -> dict[str, str]:
    names: dict[str, str] = {}
    unique = sorted({uid for uid in user_ids if uid})
    for start in range(0, len(unique), 20):
        chunk = unique[start:start + 20]
        try:
            result = subprocess.run(
                [dws_bin(), 'contact', 'user', 'get', '--user-ids', ','.join(chunk)],
                capture_output=True, text=True, timeout=120)
            payload = parse_json(result.stdout)
        except (subprocess.SubprocessError, ValueError):
            continue
        for item in (payload or {}).get('result') or []:
            model = item.get('orgEmployeeModel') or {}
            uid, name = model.get('orgUserId'), model.get('orgUserName')
            if uid and name:
                names[uid] = name
    return names


def clean_text(value) -> str:
    return ' '.join(str(value or '').split())


def select_name(value) -> str:
    if isinstance(value, dict):
        return clean_text(value.get('name'))
    return clean_text(value)


def number(value):
    if value in (None, ''):
        return None
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def code_text(value) -> str:
    text = clean_text(value)
    return text[:-2] if re.fullmatch(r'\d+\.0', text) else text


def build_snapshot(month: str | None) -> tuple[dict, list[str]]:
    ids = field_ids()
    data = dws(['record', 'query', '--base-id', BASE_ID, '--table-id', TABLE_ID,
                '--all', '--page-limit', '0', '--limit', '100'])
    raw = data.get('records') or []

    user_ids = []
    for record in raw:
        users = (record.get('cells') or {}).get(ids[USER_FIELD]) or []
        user_ids.extend(user.get('userId', '') for user in users if isinstance(user, dict))
    names = owner_names(user_ids)
    unresolved = sorted({uid for uid in user_ids if uid and uid not in names})

    records = []
    for record in raw:
        cells = record.get('cells') or {}
        row = OrderedDict()
        row['记录ID'] = record.get('recordId', '')
        for field in TEXT_FIELDS:
            value = cells.get(ids[field])
            row[field] = code_text(value) if field == '物料编码' else clean_text(value)
        row['业务结束月'] = row['业务结束月'][:7]
        for field in SELECT_FIELDS:
            row[field] = select_name(cells.get(ids[field]))
        owners = [user for user in (cells.get(ids[USER_FIELD]) or []) if isinstance(user, dict)]
        row['采购负责人'] = '、'.join(names.get(user.get('userId', ''), user.get('userId', '')) for user in owners)
        row['负责人userId'] = [user.get('userId', '') for user in owners if user.get('userId')]
        for field in NUMBER_FIELDS:
            row[field] = number(cells.get(ids[field]))
        if month and row['业务结束月'] != month:
            continue
        records.append(dict(row))

    records.sort(key=lambda row: (row['业务结束月'], row['物料编码']))
    duplicates = sorted(
        key for key, count in Counter((row['业务结束月'], row['物料编码']) for row in records).items()
        if count > 1)

    owner_counter = Counter()
    for row in records:
        for name in (row['采购负责人'] or '未指派').split('、'):
            owner_counter[name] += 1

    summary = {
        '按月份': dict(sorted(Counter(row['业务结束月'] for row in records).items())),
        '按状态': dict(Counter(row['任务状态'] or '未填写' for row in records).most_common()),
        '按优先级': dict(Counter(row['谈判优先级'] or '未填写' for row in records).most_common()),
        '按负责人': dict(owner_counter.most_common()),
    }
    snapshot = {
        'version': SNAPSHOT_VERSION,
        'source': {'base_id': BASE_ID, 'base_name': BASE_NAME, 'table_id': TABLE_ID,
                   'table_name': TABLE_NAME, 'view_id': VIEW_ID},
        'synced_at': datetime.now(TIMEZONE).isoformat(timespec='seconds'),
        'month_filter': month or '',
        'count': len(records),
        'summary': summary,
        'duplicates': [list(key) for key in duplicates],
        'records': records,
    }
    return snapshot, unresolved


def write_csv(path: Path, records: list[dict]) -> None:
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(CSV_COLUMNS)
        for row in records:
            writer.writerow([
                row.get(column) if column != '负责人userId' else '、'.join(row.get(column) or [])
                for column in CSV_COLUMNS])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--month', help='只拉取指定业务结束月（YYYY-MM）')
    parser.add_argument('--out', type=Path, help='快照路径；默认 outputs/increment_aitable_snapshot.json')
    parser.add_argument('--csv', action='store_true', help='同时在快照同目录导出 CSV')
    args = parser.parse_args()

    if args.month and not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', args.month):
        raise SystemExit('--month 必须为 YYYY-MM（月份 01-12）')

    snapshot, unresolved = build_snapshot(args.month)
    out = args.out or (OUTPUTS_ROOT / (f'increment_aitable_{args.month}.json' if args.month
                                       else 'increment_aitable_snapshot.json'))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding='utf-8')
    if args.csv:
        write_csv(out.with_suffix('.csv'), snapshot['records'])

    months = ', '.join(f'{key} {value} 条' for key, value in snapshot['summary']['按月份'].items())
    status = '、'.join(f'{key} {value}' for key, value in snapshot['summary']['按状态'].items())
    print(f'快照：{out}（{snapshot["count"]} 条）')
    print(f'月份：{months or "无"}；状态：{status or "无"}')
    if args.month and not snapshot['count']:
        print(f'注意：{args.month} 在表中没有记录，请核对业务结束月。')
    if snapshot['duplicates']:
        print(f'注意：{len(snapshot["duplicates"])} 组「业务结束月＋物料编码」重复，已保留原始记录。')
    if unresolved:
        print(f'注意：{len(unresolved)} 个负责人 userId 未解析到姓名，已保留 userId：{"、".join(unresolved)}')


if __name__ == '__main__':
    main()
