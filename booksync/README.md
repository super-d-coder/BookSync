# booksync/ · 新系统代码

> 2026-10-25 起。**从零重建的清点系统。**
> 设计文档在 [`../docs/refactor/`](../docs/refactor/00-README.md)；
> 架构已冻结（2026-10-27），见 [`../docs/refactor/04-架构设计.md`](../docs/refactor/04-架构设计.md)。
> 交接入口是项目根的 [`../HANDOFF.md`](../HANDOFF.md)。

---

## 目录（2026-10-29 实际结构，不是计划稿）

```
booksync/
├── core/
│   ├── api/schemas.py              对外契约：前端能看到的全部字段
│   ├── types/
│   │   ├── constants.py            时间格式、分页上限
│   │   └── exception.py            跨层共用的异常（重复图 / 找不到 / 格式错）
│   ├── domain/stocktake/           ★ 全部业务判断都在这里
│   │   ├── adapter/port.py         6 个接口声明，零实现
│   │   ├── model/
│   │   │   ├── entity.py           Cell / Round / Scan / Observation / Action
│   │   │   ├── enums.py            ScanStatus / RejectCode / ActionType
│   │   │   ├── valobj.py           RecognizedCell / BarcodeHit / SubmitPolicy
│   │   │   └── view.py             列表与详情要用的视图结构
│   │   └── service/
│   │       ├── scan_service.py     提交：存图 + 解条码 + 校验
│   │       ├── reading_service.py  识别：调端口 + 落 observations
│   │       ├── query_service.py    查询：列表 / 详情 / 进度 / 按格位
│   │       ├── reconcile_service.py  面级对账：应有 vs 读到 / 形近候选
│   │       └── action_service.py   复核：整格确认 / 单本处置 / 撤销
│   ├── infrastructure/
│   │   ├── db/                     connection.py（跨线程加锁）+ schema.sql
│   │   ├── recognizer/paddle.py    ★ 唯一调用引擎的地方
│   │   ├── recognizer/engine/      ★ 识别引擎（原 reader2，10-29 并入）
│   │   ├── recognizer/barcode.py   只解条码，不加载模型（亚秒级）
│   │   ├── reference/catalog_xlsx.py  馆方逐册清单 → 面级索引（对账分母）
│   │   ├── storage/repo.py         SQLite 实现，所有 SQL 只在这个文件
│   │   └── seed/positions.py       导入 6417 格
│   ├── trigger/
│   │   ├── http/                   scan / query / action 三个 controller
│   │   └── job/scan_worker.py      后台识别线程
│   └── app/                        main（装配）/ container / settings
├── web/
│   ├── index.html                  管理端（轮次 + 扫描列表 + 单次详情）
│   ├── m.html                      手机拍摄端（裁剪框 + 上传 + 手输救回）
│   ├── compare.html                格内复核页（图在上、表在下、放大镜、改号候选）
│   └── app.js / style.css          共用
└── tools/ingest.py                 命令行灌图（不启服务，用来验证）

运行数据不在 booksync/ 下，统一在项目根的 data/runtime/（不入 git，可重建）。
```

## 六层，看「它不知道什么」

| 文件夹 | 职责 | 它不知道什么 |
|---|---|---|
| `api/` | 定义外部能看到什么 | 谁实现、怎么传输 |
| `trigger/` | 把 HTTP/任务翻译成 domain 调用 | 业务规则 |
| `domain/` | **全部业务判断** | HTTP、数据库、OCR |
| `infrastructure/` | 真的读写外部世界 | 该不该做 |
| `types/` | 技术性常量/枚举/异常 | 任何业务概念 |
| `app/` | 决定用哪个实现 | 没有逻辑 |

## 三条硬规则

1. **`domain` 不 import 任何第三方库** —— 保证它能在没有 GPU、没有数据库的机器上跑测试。
2. **`infrastructure` 只实现 `domain` 声明的接口**，不反过来依赖。
3. **`app/` 是唯一 import `infrastructure` 的地方**（装配层 = `main.py` + `container.py`）。

> 这三条已由 [`../tests/test_architecture.py`](../tests/test_architecture.py) 静态落地：
> `python tests/test_architecture.py`（不需要 pytest、不 import 任何模块）。
> 业务规则在 [`../tests/test_domain_rules.py`](../tests/test_domain_rules.py)，用假仓库跑，不需要 GPU。

## 怎么跑

```bash
python main.py          # 在项目根目录执行
```

它会自己挑对的 Python、自己挑空闲端口，然后打印三个地址（管理端 / 拍摄端 / 接口文档）。
队友第一次要装依赖，见项目根的 `requirements.txt` 与 `setup.bat`。

格位表已经导入（6417 条），要重建才需要：

```bash
python -m booksync.core.infrastructure.seed.positions
```

## 与旧代码的关系（2026-10-29 整理后）

| 目录 | 现在的作用 |
|---|---|
| `recognizer/engine/` | 识别引擎本体（原 `reader2/`，2026-10-29 并入 infrastructure）。改它之后必须跑基线 |
| `data/reference/` | **唯一外部数据源**，只读 |
| `_archive/old/` | 原来根目录的 `server/`、`web/`、`tools/`、`models/`、`ref_senior/` 和旧文档，全部归档。不入 git |

> 2026-10-29 之前这里写着"`web/` 等前端重做后废弃"——已经重做完了，新前端在 `booksync/web/`。
