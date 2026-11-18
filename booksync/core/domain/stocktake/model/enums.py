# -*- coding: utf-8 -*-
"""业务枚举。

放在 domain/model 而不是 types/ —— 它们全部与业务规则绑定：
ScanStatus 的六个值直接对应 scans.status 的 CHECK 约束，流向由 service 决定。
types/ 只放与业务无关的技术常量。
"""
from enum import Enum


class ScanStatus(str, Enum):
    """一次拍摄的生命周期。与 schema.sql 的 scans.status CHECK 一一对应。"""

    QUEUED = "queued"          # 已入队，等 worker 读
    RUNNING = "running"        # worker 正在读
    DONE = "done"              # 读完，observations 已落库
    FAILED = "failed"          # 系统异常（不是"读不出来"，那是 done + 空读数）
    REJECTED = "rejected"      # 提交时校验不过，没进队列（可手输格位码救回）
    SUPERSEDED = "superseded"  # 同格后来重拍成功，这条退位（历史保留，不删）


class RejectCode(str, Enum):
    """打回原因。前端按 code 决定提示什么、给不给手输框。"""

    NO_BARCODE = "NO_BARCODE"              # 一个格位码都没解出来
    MULTI_BARCODE = "MULTI_BARCODE"        # 解出多个，不知道拍的是哪一格
    BARCODE_TOO_SMALL = "BARCODE_TOO_SMALL"  # 码太窄（**2026-11-16 起不再用于拒收**）
    CELL_NOT_FOUND = "CELL_NOT_FOUND"      # 码解出来了，但 cells 表里没有这个格位
    IMAGE_UNREADABLE = "IMAGE_UNREADABLE"  # 图打不开 / 不是图片

    CELL_CONFLICT = "CELL_CONFLICT"
    """识别完了，但**格号有争议**：系统认为它属于 A，而 A 已经有人拍过，
    两边的书又对不上（内容重合 < 60%）。读数已经落库，只是不知道该算哪一格。

    和上面几个不是一类：那些是"这张图不能用"，这个是"图很好、位置不确定"。
    会保留 cell_id，让它出现在面页的「异常」里，等人回管理端给个格号。
    """

    MERGED = "MERGED"
    """同一格被拍了两次，内容高度重合 —— 新的那条直接作废（superseded）。
    不是错误，是"这张不用再算一遍"。"""

    WORSE_RETAKE = "WORSE_RETAKE"
    """重拍的结果**比上一次差**（读出完整索书号的本数更少）。这一次作废（superseded），
    上一次保持有效，并写明原因。

    为什么要有这一条（2026-11-07）：现场重拍往往是因为"上一张漏书/模糊"，
    但第二次经常拍得更差。旧逻辑是**无条件把上一次降级**，于是好结果被顶掉、
    差结果留在格上；更糟的是新读数还可能把整格指向别的格，这一格直接变空。"""


class ActionType(str, Enum):
    """人工处置。与 schema.sql 的 actions.type CHECK 一一对应。

    只追加，不修改；撤销 = 再追加一条 REVOKE 指向原记录。
    """

    CONFIRM = "confirm"          # 这一本对 / 这一格看完了（obs_id 为空时）
    CORRECT = "correct"          # 书在本格，但索书号读错了
    WRONG_SHELF = "wrong_shelf"  # 这本书不该在这一格
    UNREADABLE = "unreadable"    # 人手也读不出（书标被挡、破损）
    RESHELVED = "reshelved"      # 已归位
    EMPTY = "empty"              # 这一格确实是空的（只能整格级，0 本书）
    DELETED = "deleted"          # 这条读数不成立（多识别：架子/缝隙/异物被当成书）
    REVOKE = "revoke"            # 撤销前面某一条
