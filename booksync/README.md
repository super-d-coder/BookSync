# booksync/ · 新系统代码

> 2026-10-25 起。**从零重建的清点系统**，与项目根的旧代码（`server/`、`reader2/`）完全隔离。
> 设计文档在 [`../docs/refactor/`](../docs/refactor/00-README.md)。
> 架构已冻结（2026-10-27），见 [`../docs/refactor/04-架构设计.md`](../docs/refactor/04-架构设计.md)。

---

## 目录

```
booksync/
├── core/
│   ├── api/                    入站契约：DTO + 统一响应
│   │   └── schemas.py
│   ├── trigger/                实现并暴露
│   │   ├── http/               Controller
│   │   └── job/                worker（队列消费）
│   ├── types/                  技术性常量 / 枚举 / 异常
│   │   ├── enums.py            ResponseCode
│   │   └── exception.py
│   ├── domain/
│   │   └── stocktake/          清点业务域（唯一）
│   │       ├── adapter/        出站契约，只有接口
│   │       │   ├── port.py        识别引擎、文件存储
│   │       │   └── repository.py  扫描记录、位置数据
│   │       ├── model/          数据形状
│   │       │   ├── entity.py      Scan / Observation / Cell
│   │       │   └── valobj.py      CallNumber / RecognizedBook / ScanStatus
│   │       └── service/        业务规则
│   ├── infrastructure/         实现出站契约
│   │   ├── recognizer/         paddle.py / fake.py
│   │   ├── storage/            sqlite_repo.py / local_files.py
│   │   ├── db/                 connection.py / migrate.py / schema.sql
│   │   └── seed/               positions.py
│   └── app/                    装配
│       ├── main.py             FastAPI + 依赖注入
│       ├── worker_app.py       worker 启动
│       └── config.py           路径、阈值
├── data/                       运行数据（不入 git）
└── tests/                      含 test_architecture.py（分层检查）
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
3. **`app/main.py` 是唯一 import `infrastructure` 的地方**（装配层）。

> 违反这三条由 `tests/test_architecture.py` 静态检查拦下。

## 怎么跑

```bash
PY="C:/Users/li119/.workbuddy/binaries/python/envs/paddle-gpu/Scripts/python.exe"

# 建表 + 导入 6417 个格位（幂等）
"$PY" -m booksync.core.infrastructure.seed.positions

# 之后（尚未实现）
"$PY" -m booksync.core.app.main        # API
"$PY" -m booksync.core.app.worker_app  # 识别队列
```

## 与旧代码的关系

| 旧目录 | 现在的作用 |
|---|---|
| `reader2/` | **不改一行**。`infrastructure/recognizer/paddle.py` 调它的底层函数 |
| `server/` | 旧 demo，只作参考 |
| `web/` | 旧页面，等前端重做后废弃 |
| `data/reference/` | **唯一外部数据源**，只读 |
