"""采购增量达成：读取多维表快照，供看板与分享页使用。"""
from __future__ import annotations

import json
from pathlib import Path

from paths import OUTPUTS_ROOT

SNAPSHOT = Path(OUTPUTS_ROOT) / 'achievement_snapshot.json'
VERSION = 2
REQUIRED = ('project', 'supplier', 'category', 'date', 'amount', 'owners', 'has_evidence')


class AchievementDataUnavailable(Exception):
    """达成快照缺失、损坏或版本不符。"""


def read_payload() -> bytes:
    """返回原始快照 JSON；页面侧只需解析一次。"""
    try:
        payload = SNAPSHOT.read_bytes()
        data = json.loads(payload)
        if data.get('version') != VERSION or not isinstance(data.get('records'), list):
            raise ValueError('快照结构不符合要求')
        for record in data['records']:
            if any(key not in record for key in REQUIRED):
                raise ValueError(f'记录缺少字段：{record.get("record_id", "?")}')
        if data.get('count') != len(data['records']):
            raise ValueError('快照条数与记录数不一致')
    except AchievementDataUnavailable:
        raise
    except (FileNotFoundError, OSError, KeyError, TypeError, ValueError) as exc:
        raise AchievementDataUnavailable(
            '达成快照缺失或不可用，请先运行 scripts/sync_achievement_aitable.py') from exc
    return payload
