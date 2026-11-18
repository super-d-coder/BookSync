# -*- coding: utf-8 -*-
"""装配层 —— 全项目**唯一**允许 import infrastructure 的地方。

换识别引擎只改这里的 `build()` 一行；换数据库只改这里的 connect()。
业务层（domain/service）对这一切一无所知。
"""
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..domain.stocktake.adapter.port import (IBarcodeReaderPort, ICatalogPort,
                                             IFileStoragePort, ILocationRepository,
                                             IRecognizerPort, IScanRepository,
                                             ITitleLookupPort)
from ..domain.stocktake.model.valobj import SubmitPolicy
from ..domain.stocktake.service.cell_infer_service import CellInferService
from ..domain.stocktake.service.reading_service import ReadingService
from ..domain.stocktake.service.action_service import ActionService
from ..domain.stocktake.service.query_service import QueryService
from ..domain.stocktake.service.reconcile_service import ReconcileService
from ..domain.stocktake.service.manual_book_service import ManualBookService
from ..domain.stocktake.service.scan_service import ScanService
from ..infrastructure.db.connection import connect, init_schema
from ..infrastructure.recognizer.barcode import ZxingBarcodeReader
from ..infrastructure.recognizer.paddle import PaddleRecognizer
from ..infrastructure.recognizer.spine import SpineRecognizer
from ..infrastructure.reference.catalog_xlsx import XlsxCatalog
from ..infrastructure.reference.cell_ranges import XlsxCellRanges
from ..infrastructure.reference.title_index import TitleIndex
from ..infrastructure.seed.positions import ensure_seeded
from ..infrastructure.storage.library import CellPhotoLibrary
from ..infrastructure.storage.repo import (LocalFileStorage,
                                          SqliteLocationRepository,
                                          SqliteScanRepository)
from . import settings

log = logging.getLogger("booksync")


@dataclass
class Container:
    conn: sqlite3.Connection
    files: IFileStoragePort
    locations: ILocationRepository
    scans: IScanRepository
    barcode: IBarcodeReaderPort
    recognizer: IRecognizerPort
    scan_service: ScanService
    reading_service: ReadingService
    query_service: QueryService
    action_service: ActionService
    manual_service: ManualBookService
    catalog: ICatalogPort
    titles: ITitleLookupPort
    reconcile_service: ReconcileService
    cell_infer: CellInferService
    library: Optional[object] = None
    """每格一张的「标准图库」（`<面>/<格号>.jpg`，交接用）。

    可以是 None：`BOOKSYNC_LIBRARY=0` 或初始化失败时就不装。
    **它不在任何业务判断里** —— 只在这两个点被调用：
    识别完成（`ReadingService`）、人工改格（`PATCH /scans/{id}/cell`）。
    """


def build(db_path: Optional[Path] = None,
          data_dir: Optional[Path] = None,
          policy: Optional[SubmitPolicy] = None) -> Container:
    data_dir = Path(data_dir or settings.DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)

    conn = connect(Path(db_path) if db_path else settings.DB_PATH)
    init_schema(conn)
    # 空库（新机器第一次跑）自动导格位，否则每一张上传都会被判"系统里没有这一格"
    try:
        n = ensure_seeded(conn)
        if n:
            log.info("格位表是空的，已从馆方登记表导入 %d 格", n)
    except SystemExit as e:                     # 有扫描数据时 seed() 会拒绝重导
        log.warning("格位自动导入跳过：%s", e)
    except Exception as e:                      # noqa: BLE001
        log.warning("格位自动导入失败（不影响启动，但上传会被判 CELL_NOT_FOUND）：%s", e)

    files = LocalFileStorage(data_dir / "scans")
    locations = SqliteLocationRepository(conn)
    scans = SqliteScanRepository(conn)
    barcode = ZxingBarcodeReader()

    if settings.ENGINE == "real":
        recognizer: IRecognizerPort = PaddleRecognizer(data_dir)
    elif settings.ENGINE == "spine":
        # 新引擎：分割每一本 + 逐本直读。旧引擎一行不动，两边可以随时切回来对比
        # （BOOKSYNC_ENGINE=real / spine，见 app/settings.py）。
        recognizer = SpineRecognizer(data_dir, settings.SPINE_MODEL)
    else:
        raise ValueError(
            f"未知的识别引擎：{settings.ENGINE}（可选 real=整带直读 / spine=分割逐本读；"
            "假引擎等测试需要时再加，别用假数据跑真流程）")

    catalog = XlsxCatalog(settings.CATALOG_XLSX)
    # 题名反查**故意用另一份表**：对账要「在馆」33547（借出的不算缺），
    # 查书名要「馆藏」33781（含借出，覆盖更全）。两份表差 234 册 = 借出数。
    titles = TitleIndex(settings.TITLE_XLSX)

    policy = policy or SubmitPolicy(min_barcode_px=settings.MIN_BARCODE_PX)

    # 索书号反推格号：I 类没贴条码，这是唯一能替掉手输格的路径。
    # 表缺了它自己会退化（ranges_of_side 返回空 → 永远"认不出"，不报错）。
    # 先于 ScanService 构造：改格撞车时要拿它比"谁更贴合这一格"。
    cell_infer = CellInferService(ranges=XlsxCellRanges(settings.CELL_RANGES_XLSX),
                                  scans=scans)
    scan_service = ScanService(files=files, locations=locations,
                               scans=scans, barcode=barcode, policy=policy,
                               cell_infer=cell_infer)

    # 每格一张的「标准图库」：`<面>/<格号>.jpg`，一格一张、同名覆盖。
    # **它是派生目录**，识别/复核一个字都不依赖它 —— 所以构造失败也不该拦启动，
    # 记一条日志、当没装（`library=None`）就行。
    library = None
    if settings.LIBRARY_ON:
        try:
            library = CellPhotoLibrary(settings.LIBRARY_DIR, files,
                                       mode=settings.LIBRARY_MODE)
        except Exception as e:                     # noqa: BLE001
            log.warning("标准图库没装上（不影响识别/复核）：%s", e)

    return Container(
        conn=conn, files=files, locations=locations, scans=scans,
        barcode=barcode, recognizer=recognizer,
        scan_service=scan_service,
        # 读完以后以读数为准重新定格（负责人 2026-11-05 定）：
        # 人标的格号只当兜底，算出来的才算数。
        reading_service=ReadingService(files=files, scans=scans,
                                      recognizer=recognizer,
                                      locations=locations, catalog=catalog,
                                      cell_infer=cell_infer, binder=scan_service,
                                      library=library),
        query_service=QueryService(scans=scans, locations=locations,
                                   titles=titles, cell_infer=cell_infer),
        action_service=ActionService(scans=scans),
        manual_service=ManualBookService(scans=scans, titles=titles,
                                         actions=ActionService(scans=scans)),
        catalog=catalog,
        titles=titles,
        reconcile_service=ReconcileService(scans=scans, locations=locations,
                                          catalog=catalog),
        cell_infer=cell_infer,
        library=library,
    )
