#!/usr/bin/env python3
"""将 SRM 价格协议版本导出作为一份月度快照写入 DuckDB raw。"""
from argparse import ArgumentParser
from datetime import datetime
from pathlib import Path

import pandas as pd

from paths import LOCAL_DATA_ROOT, TIMEZONE
from read_data import read_raw_procurement_agreement_versions
from sources.procurement_agreement_versions import COLUMNS, read_export, snapshot_month_end
from write_data import write_raw_procurement_agreement_versions


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('month', help='快照月份，格式 YYYY-MM')
    parser.add_argument('--file', type=Path, default=LOCAL_DATA_ROOT / '价格版本导出.xlsx')
    args = parser.parse_args()
    snapshot_month_end(args.month)
    frame = read_export(args.file)
    raw = frame.assign(_source_file=args.file.name, _fetched_at=datetime.now(TIMEZONE).isoformat(timespec='seconds'))
    write_raw_procurement_agreement_versions(args.month, raw)
    saved = read_raw_procurement_agreement_versions(args.month, columns=COLUMNS)
    pd.testing.assert_frame_equal(frame, saved.astype(frame.dtypes.to_dict()), check_exact=True)
    print(f'{args.month} 协议版本快照已归档，读回 {len(saved):,} 行、{len(saved.columns)} 个业务字段')


if __name__ == '__main__':
    main()
