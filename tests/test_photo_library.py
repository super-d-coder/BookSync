# -*- coding: utf-8 -*-
"""标准图库（每格一张 `<面>/<格号>.jpg`）的落盘规则。

测的是**文件动作**，不是业务：谁该是这一格的标准照片由调用方决定，
这里只保证"一格一张、同名替换、改格删旧、done 才进"。
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.domain.stocktake.model.entity import ScanStatus   # noqa: E402
from booksync.core.infrastructure.storage.library import CellPhotoLibrary  # noqa: E402


class FakeFiles:
    """只提供 abspath：图库不自己拼数据根目录，全靠这个端口。"""

    def __init__(self, root: Path):
        self.root = root

    def abspath(self, rel: str) -> str:
        return str(self.root / rel.replace("/", str(Path("/"))))


class FakeScan:
    def __init__(self, status, cell_code, image_path, scan_id=1):
        self.status = status
        self.cell_code = cell_code
        self.image_path = image_path
        self.scan_id = scan_id


def _img(root: Path, rel: str, content: bytes) -> str:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return rel


def test_library():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src_root = tmp / "scans"
        a = _img(src_root, "aa/aaa.jpg", b"A" * 100)
        b = _img(src_root, "bb/bbb.jpg", b"B" * 120)
        lib = CellPhotoLibrary(tmp / "lib", FakeFiles(src_root))

        # ① 面目录不存在会自己建；文件名就是格号
        assert lib.put("25A-3-2", a) == "written"
        f = tmp / "lib" / "25A" / "25A-3-2.jpg"
        assert f.exists() and f.read_bytes() == b"A" * 100
        assert lib.path_of("25a-3-2") == f, "格号大小写不该影响落点"

        # ② 同一张再来一次 → 'same'，不重写（mtime 不变）
        mt = f.stat().st_mtime_ns
        assert lib.put("25A-3-2", a) == "same"
        assert f.stat().st_mtime_ns == mt

        # ③ 同一格换一张 → 同名**替换**，不是并存
        assert lib.put("25A-3-2", b) == "replaced"
        assert f.read_bytes() == b"B" * 120
        assert len(list((tmp / "lib" / "25A").iterdir())) == 1, "同一格只该有一个文件"
        assert not list((tmp / "lib").rglob("*.tmp")), "临时文件没清干净"

        # ④ drop：这一格没图了就删文件（面目录留着当索引）
        assert lib.drop("25A-3-2") is True
        assert not f.exists()
        assert (tmp / "lib" / "25A").exists()
        assert lib.drop("25A-3-2") is False, "重复删不该报错"

        # ⑤ sync_scan：只有 done 才进图库
        lib.sync_scan(FakeScan(ScanStatus.DONE, "25A-1-1", a))
        assert (tmp / "lib" / "25A" / "25A-1-1.jpg").exists()
        lib.sync_scan(FakeScan(ScanStatus.SUPERSEDED, "25A-1-2", b))
        assert not (tmp / "lib" / "25A" / "25A-1-2.jpg").exists(), "作废的不该进图库"
        lib.sync_scan(FakeScan(ScanStatus.REJECTED, "25A-1-3", b))
        assert not (tmp / "lib" / "25A" / "25A-1-3.jpg").exists()

        # ⑥ 改格：旧格的文件删掉，新格写进去（不然旧格永远留着一张不归它的图）
        moved = FakeScan(ScanStatus.DONE, "25B-7-6", b)
        lib.sync_scan(moved, old_cell_code="25A-1-1")
        assert not (tmp / "lib" / "25A" / "25A-1-1.jpg").exists(), "改格后旧格没删"
        assert (tmp / "lib" / "25B" / "25B-7-6.jpg").exists()

        # ⑦ 跨块目录（面不同）也能建
        assert (tmp / "lib" / "25B").is_dir()


def main():
    test_library()


if __name__ == "__main__":
    main()
    print("OK · 标准图库落盘规则通过")
