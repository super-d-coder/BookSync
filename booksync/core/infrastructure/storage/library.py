# -*- coding: utf-8 -*-
"""每格一张的「标准图库」—— 给交接 / 给别人直接用的成品。

布局（**面级目录 + 格号做文件名**，不按照片建文件夹）：

    <root>/23A/23A-2-3.jpg
    <root>/25A/25A-3-2.jpg

三条规矩（主人 2026-11-16 定）：

1. **一格一张**。同一格再来一张就**替换**同名的旧文件（不是并排堆着）。
   面目录不存在就现建 —— 所以可以**从 0 开始**，不需要先导入什么。
2. **它只是派生视图，不是事实来源**。库里每张图都能从 `scans` 重算出来，
   删掉整个目录也不丢数据（要重建跑 `tools/library.py --build`）。
   所以这里**不做任何判断**：谁该是这一格的标准照片，由上层（`sync_scan` 的调用方）
   按"当前是否 `done`"决定，这里只负责落盘/替换/删除。
3. **默认复制，不是硬链接**。这个目录是要整包拷给别人的：
   硬链接跨盘就断，而且有人改图库里的文件会改到原始证据（同一 inode）。
   `mode="link"` 留给"同盘、只给自己看"的场景，跨设备时自动退回复制。

原子性：先写 `<格号>.jpg.tmp` 再 `os.replace` —— 拷到一半断掉也不会留下半张图。
"""

import hashlib
import logging
import os
import shutil
from pathlib import Path
from typing import Optional

log = logging.getLogger("booksync.library")


class CellPhotoLibrary:
    """`<root>/<面>/<格号>.jpg` 的一格一张图库。

    面 = 格号第一段（`25A-3-2` → `25A`）；不另查库，格号里已经带了。
    """

    def __init__(self, root: Path, files, mode: str = "copy") -> None:
        self.root = Path(root)
        self.files = files
        self.mode = "link" if str(mode).lower() == "link" else "copy"

    # ── 路径 ────────────────────────────────────────────────

    @staticmethod
    def side_of(cell_code: str) -> str:
        return str(cell_code).strip().upper().split("-", 1)[0]

    def path_of(self, cell_code: str) -> Path:
        code = str(cell_code).strip().upper()
        return self.root / self.side_of(code) / f"{code}.jpg"

    # ── 写 / 删 ─────────────────────────────────────────────

    def put(self, cell_code: str, image_path: str) -> str:
        """把这张图放到这一格的位置上。返回 'same' / 'written' / 'replaced'。

        `image_path` 是**库里的相对路径**（`scans.image_path` 那种），
        真身由 `IFileStoragePort.abspath()` 解析 —— 图库不自己拼数据根目录。
        """
        src = Path(self.files.abspath(image_path))
        dst = self.path_of(cell_code)
        if not src.exists():
            raise FileNotFoundError(f"源图不存在：{src}")

        existed = dst.exists()
        # 已经是同一张就不再动（重拍同一张 / 重复触发，别无谓地改 mtime）
        if existed and self._same_image(src, dst):
            return "same"

        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        try:
            if self.mode == "link":
                try:
                    if tmp.exists():
                        tmp.unlink()
                    os.link(src, tmp)
                except OSError:
                    # 跨盘 / 文件系统不支持硬链接 → 退回复制，别让图库因此失败
                    self._copy(src, tmp)
            else:
                self._copy(src, tmp)
            os.replace(tmp, dst)          # 原子替换：不会出现半张图
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return "replaced" if existed else "written"

    def drop(self, cell_code: str) -> bool:
        """这一格不再有标准照片了（改绑走了 / 整格置空）→ 删掉文件。

        面目录留着不删：交接时目录结构本身就是"这一面有哪几格"的索引。
        """
        p = self.path_of(cell_code)
        if not p.exists():
            return False
        try:
            p.unlink()
            return True
        except OSError as e:
            log.warning("图库删除失败 %s：%s", p, e)
            return False

    # ── 按一条拍摄的最终状态同步 ─────────────────────────────

    def sync_scan(self, scan, old_cell_code: Optional[str] = None) -> None:
        """按拍摄的**最终状态**同步图库。调用点只有两个：

        · 识别完成（`ReadingService.process` 返回的那一刻，撞车/作废都已经定案）
        · 人工改格（`PATCH /scans/{id}/cell` 之后）

        `done` → 它就是这个格子的标准照片（同名替换）；
        否则 → 不进来，而且如果它是**从别的格改过来的**，把旧格那份删掉
        （否则那一格会永远留着一张已经不归它的图）。
        """
        from ...domain.stocktake.model.entity import ScanStatus

        code = (scan.cell_code or "").strip().upper()
        if old_cell_code and old_cell_code.strip().upper() != code:
            self.drop(old_cell_code)
        if scan.status is not ScanStatus.DONE or not code or not scan.image_path:
            return
        action = self.put(code, scan.image_path)
        log.info("图库 %s：%s → %s", action, scan.image_path, self.path_of(code))

    # ── 内部 ────────────────────────────────────────────────

    def _copy(self, src: Path, tmp: Path) -> None:
        if tmp.exists():
            tmp.unlink()
        shutil.copyfile(src, tmp)          # copyfile 不拷权限位，避免只读属性带过去

    @staticmethod
    def _same_image(a: Path, b: Path) -> bool:
        """同一张图？先比大小挡掉大部分，再比 sha256（一次 1ms 级，可接受）。"""
        try:
            sa, sb = a.stat(), b.stat()
        except OSError:
            return False
        if sa.st_size != sb.st_size:
            return False
        if (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino):
            return True                    # 硬链接：同一个 inode，直接算同一张
        return CellPhotoLibrary._sha(a) == CellPhotoLibrary._sha(b)

    @staticmethod
    def _sha(p: Path) -> str:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
