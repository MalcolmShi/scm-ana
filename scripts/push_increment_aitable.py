#!/usr/bin/env python3
"""采购增量：把某月派发任务推送进钉钉多维表「采购增量识别」。

对应 references/procurement-increment.md 的「已有目标表」约定。

用法：
  uv run python scripts/push_increment_aitable.py 2026-09
  uv run python scripts/push_increment_aitable.py 2026-09 --skip-existing-materials
  uv run python scripts/push_increment_aitable.py 2026-09 --dry-run
  uv run python scripts/push_increment_aitable.py 2026-09 --pause-flow G-FLOW-xxx

去重规则（两层）：
  - 同月去重：表内已有「业务结束月 + 物料编码」的记录不重复新建（重跑天然幂等）；
  - 跨月去重：--skip-existing-materials 时，物料编码已在表内任意月份出现过的也不再新建。
    用于补推历史月份时避免同一物料在表里出现两次。

保护规则：
  - 只写系统生成字段，不覆盖采购员维护的任务状态（同月已有记录直接跳过，不更新）；
  - 单批 ≤100 条，每批带 client-token 并落账；写入失败即停止，不盲目重放；
  - 写后回读核对当月条数，结果与预期不一致时报告。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import uuid
from datetime import datetime
from pathlib import Path

import pandas as pd

from dispatch_rules import OWNER_USER_IDS
from export_dispatch_tasks import FIELDS, build_records, category_map
from paths import PROJECT_ROOT, TIMEZONE
from read_data import read_outputs

BASE_ID = '14lgGw3P8vvePdElTn1v0p3A85daZ90D'
TABLE_ID = 'qzEedcw'
CORP_ID = 'ding401e19383a789223'
SCENE = 'procurement_increment'
BATCH_SIZE = 100
LEDGER = PROJECT_ROOT / 'outputs' / 'increment_push_ledger.json'

SELECT_FIELDS = {'谈判优先级', '任务状态'}
USER_FIELDS = {'采购负责人'}


def dws(args: list[str], timeout: int = 180) -> dict:
    cmd = ['dws', 'aitable'] + args + ['--format', 'json']
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    payload = None
    for stream in (r.stdout, r.stderr):
        s = (stream or '').strip()
        if s.startswith('{'):
            try:
                payload = json.loads(s)
                break
            except json.JSONDecodeError:
                pass
    if payload is None:
        raise RuntimeError(f'dws 输出不可解析: {r.stdout[:300]} | stderr: {r.stderr[:300]}')
    if payload.get('error'):
        raise RuntimeError(f'dws 调用失败: {json.dumps(payload["error"], ensure_ascii=False)[:500]}')
    if not payload.get('success') and 'data' not in payload:
        raise RuntimeError(f'dws 返回异常: {json.dumps(payload, ensure_ascii=False)[:500]}')
    return payload.get('data') or {}


def schema() -> dict[str, dict]:
    """字段名 → {id, type, options(name→id)}；写入前必须按实际表头组装。"""
    fields = dws(['field', 'get', '--base-id', BASE_ID, '--table-id', TABLE_ID])['fields']
    out = {}
    for f in fields:
        options = {o['name']: o['id'] for o in (f.get('config') or {}).get('options', []) or []}
        out[f['fieldName']] = {'id': f['fieldId'], 'type': f['type'], 'options': options}
    missing = [name for name in FIELDS if name not in out]
    if missing:
        raise SystemExit(f'目标表缺少字段：{missing}')
    return out


def code(value) -> str:
    """物料编码归一：本地是整数、表里是文本，统一成不含小数点的字符串再比对。"""
    s = str(value or '').strip()
    if s.endswith('.0'):
        s = s[:-2]
    return s


def existing(table: dict[str, dict]) -> list[dict]:
    """拉取全表的业务结束月与物料编码，作为去重依据。"""
    args = ['record', 'query', '--base-id', BASE_ID, '--table-id', TABLE_ID, '--all',
            '--page-limit', '0', '--limit', '100',
            '--field-ids', f'{table["业务结束月"]["id"]},{table["物料编码"]["id"]}']
    data = dws(args)
    rows = []
    for rec in data.get('records', []):
        cells = rec.get('cells', {})
        rows.append({'月份': str(cells.get(table['业务结束月']['id']) or '').strip(),
                     '物料编码': code(cells.get(table['物料编码']['id']))})
    return rows


def to_cells(record: dict, table: dict[str, dict]) -> dict:
    """本地记录 → 钉钉 cells：singleSelect 写选项名，user 写真实 userId。"""
    cells = {}
    for name in FIELDS:
        value = record.get(name)
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        spec = table[name]
        if name in USER_FIELDS:
            uid = OWNER_USER_IDS.get(str(value))
            if not uid:
                raise SystemExit(f'负责人「{value}」没有 userId 映射，停止写入（物料 {record.get("物料编码")}）')
            cells[spec['id']] = [{'userId': uid, 'corpId': CORP_ID}]
        elif name in SELECT_FIELDS:
            if str(value) not in spec['options']:
                raise SystemExit(f'选项「{value}」不在字段「{name}」里，停止写入')
            cells[spec['id']] = str(value)
        elif spec['type'] == 'number':
            cells[spec['id']] = round(float(value), 4)
        else:
            cells[spec['id']] = str(value)
    return cells


def load_ledger() -> dict:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text(encoding='utf-8'))
    return {}


def save_ledger(ledger: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding='utf-8')


def set_flow(paused: bool) -> None:
    action = 'disable' if paused else 'enable'
    dws(['workflow', action, '--base-id', BASE_ID, '--workflow-id', FLOW_ID, '-y'])


FLOW_ID = 'G-FLOW-103C6B940374213ED4CB0007'


def main() -> None:
    parser = argparse.ArgumentParser(description='推送采购增量派发任务到钉钉多维表')
    parser.add_argument('end_month', help='业务结束月 YYYY-MM')
    parser.add_argument('--priority', default='优先谈判', help='谈判优先级过滤；传 all 表示不过滤')
    parser.add_argument('--skip-existing-materials', action='store_true',
                        help='物料编码在表内任意月份出现过的都不再新建（补推历史月份用）')
    parser.add_argument('--pause-flow', metavar='FLOW_ID',
                        help='写入期间临时禁用该自动化，写完恢复；传 none 不处理')
    parser.add_argument('--dry-run', action='store_true', help='只统计不写入')
    args = parser.parse_args()

    month = args.end_month
    if not pd.Period(month, freq='M'):
        parser.error('结束月必须为 YYYY-MM')
    end = pd.Period(month, freq='M').end_time.date().isoformat()

    frame = read_outputs(SCENE, end)
    if args.priority != 'all':
        frame = frame[frame['谈判优先级'] == args.priority]
    if frame.empty:
        parser.exit(1, f'没有可推送的记录：{month} / {args.priority}\n')
    records, unmapped = build_records(frame, category_map())

    table = schema()
    rows = existing(table)
    same_month = {r['物料编码'] for r in rows if r['月份'] == month}
    any_month = {r['物料编码'] for r in rows if r['物料编码']}
    blocked = any_month if args.skip_existing_materials else same_month
    todo = [r for r in records if code(r['物料编码']) not in blocked]
    skipped = len(records) - len(todo)

    print(f'业务月份 {month}；优先级 {args.priority}；本地 {len(records)} 条')
    print(f'表内已有：本月 {len(same_month)} 个物料，全部月份 {len(any_month)} 个物料')
    print(f'去重跳过 {skipped} 条 → 待写入 {len(todo)} 条')
    if unmapped:
        detail = '；'.join(f'{cat} {n} 条' for cat, n in unmapped.items())
        print(f'未匹配负责人规则（兜底）：{detail}')
    if not todo:
        print('没有需要新增的记录。')
        return
    if args.dry_run:
        print('dry-run：未写入。')
        return

    ledger = load_ledger()
    run = {'priority': args.priority, 'skip_existing_materials': args.skip_existing_materials,
           'started_at': datetime.now(TIMEZONE).isoformat(timespec='seconds'), 'batches': []}
    ledger[month] = run

    paused = args.pause_flow and args.pause_flow != 'none'
    if paused:
        set_flow(paused=True)
        print(f'已暂停自动化 {args.pause_flow}')
    try:
        created = 0
        for start in range(0, len(todo), BATCH_SIZE):
            chunk = todo[start:start + BATCH_SIZE]
            cells = [{'cells': to_cells(r, table)} for r in chunk]
            token = str(uuid.uuid4())
            batch = {'index': start // BATCH_SIZE + 1, 'token': token,
                     'count': len(chunk), 'status': 'pending'}
            run['batches'].append(batch)
            save_ledger(ledger)
            data = dws(['record', 'create', '--base-id', BASE_ID, '--table-id', TABLE_ID,
                        '--client-token', token,
                        '--records', json.dumps(cells, ensure_ascii=False)], timeout=300)
            ids = [rec.get('recordId') for rec in data.get('records', [])]
            batch.update(status='ok', record_ids=ids)
            created += len(chunk)
            save_ledger(ledger)
            print(f'  批次 {batch["index"]}：{len(chunk)} 条写入成功（累计 {created}）')
    finally:
        if paused:
            set_flow(paused=False)
            print(f'已恢复自动化 {args.pause_flow}')

    after = existing(table)
    month_count = sum(1 for r in after if r['月份'] == month)
    print(f'回读核对：{month} 共 {month_count} 条；表内合计 {len(after)} 条')
    if month_count < len(todo):
        parser.exit(2, f'条数不足，预期 {len(todo)} 条，实际 {month_count} 条，请对账后再决定是否重跑\n')


if __name__ == '__main__':
    main()
