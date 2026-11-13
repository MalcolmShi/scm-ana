#!/usr/bin/env python3
"""采购增量达成：读取钉钉多维表「降本识别达成」，落成本地快照。

用法：
  uv run python scripts/sync_achievement_aitable.py
  uv run python scripts/sync_achievement_aitable.py --out outputs/achievement_snapshot.json

说明：
  - 只读，不写多维表；
  - 负责人字段的 userId 通过通讯录解析成姓名，解析不到时退回 userId；
  - 快照是看板的唯一数据来源，重新同步后需重建分享页才会更新已发布页面。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from paths import OUTPUTS_ROOT, TIMEZONE

BASE_ID = '14lgGw3P8vvePdElTn1v0p3A85daZ90D'
TABLE_ID = 'joVl8ao'
TABLE_NAME = '降本识别达成'
BASE_NAME = '降本识别'

FIELD_NAMES = {
    'project': '降本项目名称',
    'supplier': '供应商',
    'category': '大类',
    'date': '谈判达成日期',
    'amount': '预计降本金额（万）',
    'owner': '负责人',
    'approval': '采购业务审批（编号/截图）',
    'created': '创建时间',
}
OPTIONAL_FIELDS = {'category'}
AMOUNT_UNIT = '万元'
SNAPSHOT_VERSION = 2


def dws_bin() -> str:
    found = shutil.which('dws')
    if found:
        return found
    fallback = Path.home() / '.workbuddy' / 'binaries' / 'node' / 'cli-connector-packages' / 'bin' / 'dws'
    if fallback.exists():
        return str(fallback)
    raise SystemExit('找不到 dws 命令，无法读取钉钉多维表')


def dws(args: list[str], timeout: int = 180) -> dict:
    cmd = [dws_bin(), 'aitable'] + args + ['--format', 'json']
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    payload = None
    for stream in (result.stdout, result.stderr):
        text = (stream or '').strip()
        start = text.find('{')
        if start < 0:
            continue
        try:
            payload = json.loads(text[start:])
            break
        except json.JSONDecodeError:
            continue
    if payload is None:
        raise SystemExit(f'dws 输出不可解析：{result.stdout[:300]} | {result.stderr[:300]}')
    if payload.get('error'):
        raise SystemExit(f'dws 调用失败：{json.dumps(payload["error"], ensure_ascii=False)[:500]}')
    if not payload.get('success') and 'data' not in payload:
        raise SystemExit(f'dws 返回异常：{json.dumps(payload, ensure_ascii=False)[:500]}')
    return payload.get('data') or {}


def field_map() -> dict[str, str]:
    """按字段名称解析 fieldId；名称带单位后缀时按前缀匹配。"""
    fields = dws(['field', 'get', '--base-id', BASE_ID, '--table-id', TABLE_ID])['fields']
    resolved: dict[str, str] = {}
    missing = []
    for key, name in FIELD_NAMES.items():
        exact = [item for item in fields if item['fieldName'] == name]
        prefix = [item for item in fields if item['fieldName'].startswith(name)]
        hit = (exact or prefix)
        if hit:
            resolved[key] = hit[0]['fieldId']
        elif key not in OPTIONAL_FIELDS:
            missing.append(name)
    if missing:
        raise SystemExit(f'多维表缺少字段：{missing}')
    return resolved


def owner_names(user_ids: list[str]) -> dict[str, str]:
    """批量解析负责人姓名；通讯录不可用时保留 userId，不阻断看板。"""
    names: dict[str, str] = {}
    unique = sorted({uid for uid in user_ids if uid})
    for start in range(0, len(unique), 20):
        chunk = unique[start:start + 20]
        try:
            result = subprocess.run(
                [dws_bin(), 'contact', 'user', 'get', '--user-ids', ','.join(chunk)],
                capture_output=True, text=True, timeout=120)
            payload = json.loads(result.stdout[result.stdout.index('{'):])
        except (subprocess.SubprocessError, ValueError):
            continue
        for item in payload.get('result') or []:
            model = item.get('orgEmployeeModel') or {}
            uid, name = model.get('orgUserId'), model.get('orgUserName')
            if uid and name:
                names[uid] = name
    return names


def clean_text(value) -> str:
    return ' '.join(str(value or '').split())


def approval_note(value) -> tuple[bool, str]:
    """审批凭证字段是富文本：有图视为已上传，纯文本保留摘要。"""
    if isinstance(value, dict):
        markdown = value.get('markdown') or ''
    else:
        markdown = str(value or '')
    if '![' in markdown:
        return True, '审批截图'
    text = clean_text(markdown.replace(']()', ''))
    return False, text[:60]


def build_snapshot() -> dict:
    ids = field_map()
    data = dws(['record', 'query', '--base-id', BASE_ID, '--table-id', TABLE_ID,
                '--all', '--page-limit', '0', '--limit', '100'])
    records = data.get('records') or []
    names = owner_names([
        user.get('userId', '')
        for record in records
        for user in (record.get('cells', {}).get(ids['owner']) or [])
    ])

    rows = []
    for record in records:
        cells = record.get('cells') or {}
        amount = cells.get(ids['amount'])
        try:
            amount = float(amount) if amount not in (None, '') else 0.0
        except (TypeError, ValueError):
            amount = 0.0
        owners = [user.get('userId', '') for user in (cells.get(ids['owner']) or [])]
        has_evidence, note = approval_note(cells.get(ids['approval']))
        rows.append({
            'record_id': record.get('recordId', ''),
            'project': clean_text(cells.get(ids['project'])),
            'supplier': clean_text(cells.get(ids['supplier'])),
            'category': clean_text(cells.get(ids.get('category'))) if ids.get('category') else '',
            'date': str(cells.get(ids['date']) or '')[:10],
            'amount': round(amount, 4),
            'owners': [names.get(uid, uid) for uid in owners if uid],
            'owner_ids': owners,
            'has_evidence': has_evidence,
            'evidence_note': note,
            'created_at': str(cells.get(ids['created']) or '')[:19],
        })

    rows.sort(key=lambda row: (row['date'], -row['amount'], row['project']))
    total = round(sum(row['amount'] for row in rows), 4)
    return {
        'version': SNAPSHOT_VERSION,
        'source': {'base_id': BASE_ID, 'base_name': BASE_NAME,
                   'table_id': TABLE_ID, 'table_name': TABLE_NAME},
        'amount_unit': AMOUNT_UNIT,
        'synced_at': datetime.now(TIMEZONE).isoformat(timespec='seconds'),
        'count': len(rows),
        'total_amount': total,
        'records': rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=OUTPUTS_ROOT / 'achievement_snapshot.json')
    args = parser.parse_args()

    snapshot = build_snapshot()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'快照：{args.out}（{snapshot["count"]} 条，合计 {snapshot["total_amount"]:,.2f} 万元）')


if __name__ == '__main__':
    main()
