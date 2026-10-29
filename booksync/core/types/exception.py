# -*- coding: utf-8 -*-
"""全项目共用的异常。

为什么要有这一层：`infrastructure` 抛的错和 `domain` 抛的错必须是**同一套类型**，
否则同一件事（比如"这张图传过了"）会在两个地方叫两个名字，
上层就要 catch 两遍。这里只放"跨层要认的错"，具体的业务错误仍在各自模块里定义。

继承关系刻意简单：只有一层 `AppError`，方便 trigger 层统一翻译成 HTTP 状态码。
"""
from typing import Optional


class AppError(Exception):
    """所有"可预期的失败"的基类。

    不可预期的（程序 bug、第三方库炸了）不要包成它 —— 那些应该原样冒到 500，
    并且留下 traceback，包起来反而查不到。
    """

    http_status = 500

    def __init__(self, message: str, detail: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.detail = detail


class DuplicateImageError(AppError):
    """同一轮里这张图已经传过了。"""

    http_status = 409

    def __init__(self, scan_id: int):
        super().__init__("这张图本轮已经传过了")
        self.scan_id = scan_id


class NotFoundError(AppError):
    """要的东西不存在（格位码查不到、scan_id 不存在）。"""

    http_status = 404


class InvalidInputError(AppError):
    """格式不对（格位码不成形）。"""

    http_status = 400
