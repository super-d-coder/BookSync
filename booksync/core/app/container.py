# -*- coding: utf-8 -*-
"""装配层 —— 全项目**唯一**允许 import infrastructure 的地方。

换识别引擎只改这里的 `build()` 一行；换数据库只改这里的 connect()。
业务层（domain/service）对这一切一无所知。
"""
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..domain.stocktake.adapter.port import (IBarcodeReaderPort, IFileStoragePort,
                                             ILocationRepository, IRecognizerPort,
                                             IScanRepository)
from ..domain.stocktake.model.valobj import SubmitPolicy
from ..domain.stocktake.service.reading_service import ReadingService
from ..domain.stocktake.service.action_service import ActionService
from ..domain.stocktake.service.query_service import QueryService
from ..domain.stocktake.service.scan_service import ScanService
from ..infrastructure.db.connection import connect, init_schema
from ..infrastructure.recognizer.barcode import ZxingBarcodeReader
from ..infrastructure.recognizer.paddle import PaddleRecognizer
from ..infrastructure.storage.repo import (LocalFileStorage,
                                          SqliteLocationRepository,
                                          SqliteScanRepository)
from . import settings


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


def build(db_path: Optional[Path] = None,
          data_dir: Optional[Path] = None,
          policy: Optional[SubmitPolicy] = None) -> Container:
    data_dir = Path(data_dir or settings.DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)

    conn = connect(Path(db_path) if db_path else settings.DB_PATH)
    init_schema(conn)

    files = LocalFileStorage(data_dir / "scans")
    locations = SqliteLocationRepository(conn)
    scans = SqliteScanRepository(conn)
    barcode = ZxingBarcodeReader()

    if settings.ENGINE == "real":
        recognizer: IRecognizerPort = PaddleRecognizer(data_dir)
    else:
        raise ValueError(
            f"未知的识别引擎：{settings.ENGINE}（目前只实现 real；"
            "假引擎等测试需要时再加，别用假数据跑真流程）")

    policy = policy or SubmitPolicy(min_barcode_px=settings.MIN_BARCODE_PX)

    return Container(
        conn=conn, files=files, locations=locations, scans=scans,
        barcode=barcode, recognizer=recognizer,
        scan_service=ScanService(files=files, locations=locations,
                                 scans=scans, barcode=barcode, policy=policy),
        reading_service=ReadingService(files=files, scans=scans,
                                      recognizer=recognizer),
        query_service=QueryService(scans=scans, locations=locations),
        action_service=ActionService(scans=scans),
    )
