# HANDOFF · BookSync 清点系统

> **唯一入口。** 新会话/新模型先读这一份。
> 最后更新：2026-10-29 · 维护规则：**状态变了就改这一份**，不要新增平行的交接文档。

---

## 0. 三十秒读懂

| 问题 | 答案 |
|---|---|
| 这是什么 | **图书馆清点系统**（不是"错架识别系统"，名字会误导） |
| 谁在用 | 馆员拍照 → 后台读书 → 人复核 → 得出"少了哪些书" |
| 输出单位 | 一个格子（`34B-5-2` = 34 架 · B 面 · 第 5 列 · 第 2 层，约 25~30 本） |
| 规模 | 2 层楼、65 架、130 面、**6417 格** |
| 现在做到哪 | **拍 → 读 → 复核 已全线跑通**；对账（和馆方清单比）**还没做** |
| 识别成绩 | 整带直读，真值格 28/32 索书号一字不差（87.5%），一张 8~16 秒 |
| 下一步 | 拍 I 类做端到端对账（I 类是唯一有逐册清单的类别） |

---

## 1. 跑起来

```bash
python main.py
```

就这样。它会自己挑对的 Python（项目 `.venv` → 本机已装依赖的环境），
端口被占自动往后挪，然后打印三个地址：

```
管理端    http://localhost:8000
拍摄端    http://localhost:8000/m.html
接口文档  http://localhost:8000/docs
```

队友第一次要装依赖（`setup.bat` 或 `pip install -r requirements.txt`），之后同样一条命令。
有 N 卡再跑 `setup-gpu.bat` 换 GPU 版（一张 12 秒 → CPU 要 1 分钟）。

**手机上用**：同一个 wifi，打开 `http://<电脑IPv4>:8000/m.html`。

---

## 2. 业务动线（已实现）

```
① 手机 /m.html
   拍照 → 拖框（书顶 / 左右书边 / 下沿要带住层板条码）→ 上传
   ↓ 1 秒内
   绿卡「34B-5-2 已收下」  或  红卡「没读到码 / 读到两个 / 码太小」+ 手输框
   ↓
② 后台线程（服务进程内，单线程）
   取任务 → 调内置引擎整带直读 → 落 observations → 同格旧的 done 降级
   ↓ 约 12 秒一格
③ 管理端 /
   左栏轮次 · 顶部「已拍摄/6417」「已识别书数/馆方总数」
   筛选：全部 / 待识别 / 已处理 / 未处理
   点一行 → 原图 + 逐本读数 + 未归位碎片 → 每本「对/改号/读不出」→ 整格确认
```

**「已处理」的判定**：存在一条整格级处置（`actions.obs_id IS NULL`）。
单本改了但没整格确认，仍算未处理 —— 因为剩下没点的书还没人看。

---

## 3. 目录（只列还在用的）

```
main.py                    启动入口（自选解释器、自选端口）
requirements.txt           依赖（CPU 版 paddle）
setup.bat / setup-gpu.bat  装环境（一次性）

booksync/
  core/
    api/schemas.py         对外契约：前端能看到的全部字段
    types/                 技术常量与共用异常
    domain/stocktake/      **全部业务判断**
      model/               entity / valobj / enums / view
      adapter/port.py      五个接口声明，零实现
      service/             scan（提交）/ reading（识别）/ query（查询）/ action（复核）
    infrastructure/        真正读写外部世界
      recognizer/paddle.py  ★唯一调用引擎的地方
      recognizer/engine/    ★识别引擎（原 reader2，10-29 并入）
      recognizer/barcode.py 只解条码，不加载模型（亚秒级）
      storage/repo.py      SQLite 实现，所有 SQL 只在这个文件
      db/                  connection + schema.sql
      seed/positions.py    导入 6417 格
    trigger/
      http/                四个 controller
      job/scan_worker.py   后台识别线程
    app/                   main（装配）/ container / settings
  web/                     index.html（管理端）m.html（拍摄端）app.js style.css

data/
  book/                      测试图（1~5 原图 + *处理.jpg 裁剪版）
  truth/                     真值 34B-5-2（32 本人工复核）
  reference/                 馆方原始数据（**只读**，别写）
  runtime/                   运行数据（gitignore，可重建）：库 / 上传图 / 引擎缓存
docs/refactor/             设计文档（01 事实 / 02 表 / 03 路线 / 04 架构）
docs/README.md             哪个文档还算数
_archive/old/              旧系统整体归档（不入 git）
```

---

## 4. 已冻结（改它要走文档评审）

| 项 | 文件 | 文档 |
|---|---|---|
| 8 张表 | `booksync/core/infrastructure/db/schema.sql` | `docs/refactor/02` |
| 六层 + import 方向 | `booksync/core/` | `docs/refactor/04` |

三条硬规则：

1. `domain` 不 import 任何第三方库（保证测试不需要 GPU）
2. `infrastructure` 只实现 `domain` 声明的接口
3. `app/` 是唯一 import `infrastructure` 的层

> 第三条还没落地成测试（`test_architecture.py` 不存在）。现在靠自觉，将来必须补。

---

## 5. 没做（不是忘了，是卡在外部）

| 项 | 卡在什么 |
|---|---|
| **对账**（库里有、系统没读到） | 需要 I 类照片扫一遍 + 馆方 J 类逐册清单。降级方案：没架位号就用索书号区间切 |
| 馆方 J 类导出 | 只硬性需要 `索书号` + `流通状态`（在馆/借出）两列 |
| `test_architecture.py` | 还没写；分层目前只是口头约定 |
| 分页 | 列表一次拉 500 条，6417 格满了会卡 |
| 裁剪自动建议框 | 现在框位置是固定默认值，要人拖 |

---

## 6. 已知的坑（每条都花过代价）

| 坑 | 说明 |
|---|---|
| **改引擎必须跑基线** | 引擎在 `booksync/core/infrastructure/recognizer/engine/`（原 reader2）。任何改动后跑 `1处理.jpg`，必须仍是 **31 条 / 28 正确**，变了就是改坏了 |
| **「读数」≠「本数」** | 一格可能读到 79 段文字，其中只有 24 段有索书号，其余是书名碎片。界面必须分开写，写"79 本"是错的 |
| **同图同轮只能传一次** | `UNIQUE(round_id, image_sha256)`。重拍可以，重复上传会被 409 挡 |
| **裁剪下沿要带住条码** | 实测裁剪版下板距底边只剩 56px，再裁一点就断，而且系统不会报错，只会静默读少几本 |
| **拍两格会被拒** | 未裁剪的原图几乎都会读到上下两个码 → `MULTI_BARCODE`。这是设计，不是 bug |
| **sqlite 跨线程** | FastAPI 同步端点在线程池里跑，连接用 `check_same_thread=False` + 一把递归锁（`LockedConnection`） |
| **Windows 上 `os.execv` 不是真替换** | 它是"起新进程 + 自己退出"，父进程一退托管环境就认为服务结束。要用 `subprocess.call` |
| **整图送 VL / YOLO 开箱切书** | 都实测过，不行。VL 会编造（0/32）；YOLO 框重叠 57%，切出来逐本 OCR 只有 37.5% |
| **馆方 Excel 有录入错误** | 字母 I 被录成数字 1（`1712.45` 实为 `I712.45`），会让整面 600 册一条都切不中。只改副本，留台账 |

---

## 7. 文档地图

| 文档 | 读它的时机 |
|---|---|
| **本文件** | 任何时候，先读这个 |
| `docs/README.md` | 想确认"哪个文档还算数" |
| `docs/refactor/01-已核实的事实.md` | 需要知道物理模型、楼层、阅读链、已拍板的决定 |
| `docs/refactor/02-数据库设计.md` | 要改表、加字段、写 SQL |
| `docs/refactor/04-架构设计.md` | 要写代码 / 改目录结构 |
| `docs/reader2-识别链路-权威说明.md` | **包装识别引擎时必读**（12 条实现事实 F1~F12） |
| `docs/archive/`、`_archive/` | 考古用，**不代表现状** |

---

## 8. 三条判断标准

不确定某个做法对不对，用这三条自检：

1. **换个引擎，业务层要不要改？** 要改 = 边界没切干净
2. **同一张图跑两次，结果一样吗？** 不一样 = 有隐藏状态
3. **这条数据将来能重算吗？** 不能 = 把派生当事实存了
