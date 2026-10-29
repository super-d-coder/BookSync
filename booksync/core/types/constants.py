# -*- coding: utf-8 -*-
"""技术常量与工具 —— 与业务无关，谁都可以用。"""
from datetime import datetime

TIME_FMT = "%Y-%m-%dT%H:%M:%S"
"""全库统一的时间格式（字符串，ISO 8601 无时区）。选它是因为：
SQLite 按字符串比较时间，这个格式的字典序等于时间序，可以直接 ORDER BY / BETWEEN。"""

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500


def now_iso() -> str:
    return datetime.now().strftime(TIME_FMT)
