"""SRM 采购价格协议版本导出。每月快照保留该次导出中的全部历史版本。"""
from __future__ import annotations

from calendar import monthrange
from datetime import date
from pathlib import Path

import pandas as pd

DATASET = 'procurement_agreement_versions'
SHEET = 'Result 1'
COLUMNS = (
    '协议编号', '协议名称', '管理组织', '版本号', '版本生效日期', '采购模式',
    '供应商编码', '供应商名称', '产品编码', '产品名称', '规格', '含税单价',
    '税率', '生效日期（明细）', '有效期至（明细）', '适用组织编码',
)
NUMERIC_TYPES = {'版本号': 'Int64', '含税单价': 'Float64', '税率': 'Float64'}


def snapshot_month_end(month: str) -> str:
    """以月末日期标识一个完整快照，读取时必须指定月份。"""
    try:
        first = date.fromisoformat(f'{month}-01')
    except ValueError as exc:
        raise ValueError(f'快照月份应为 YYYY-MM：{month!r}') from exc
    return first.replace(day=monthrange(first.year, first.month)[1]).isoformat()


def read_export(path: Path) -> pd.DataFrame:
    """读取明细表，保留原字段、编码文本及数值缺失。"""
    dtypes = dict.fromkeys(COLUMNS, 'string') | NUMERIC_TYPES
    frame = pd.read_excel(path, sheet_name=SHEET, dtype=dtypes, keep_default_na=False, na_values=[''])
    if tuple(frame.columns) != COLUMNS:
        raise ValueError(f'{path.name} 的协议版本表头不符合预期：{list(frame.columns)}')
    if frame.empty:
        raise ValueError(f'{path.name} 没有协议版本明细')
    return frame
