# A 交付 · 2026-11-03

## 1. 改了哪些文件

分支 `feat/a-manual-field`。全部是本会话改动，开工 `git status --short` 为空；无他人未提交改动。未 commit，未 push。

- `D:\desktop\vs\booksync\BookSync\booksync\core\api\schemas.py`：声明现场核查分页响应。
- `D:\desktop\vs\booksync\BookSync\booksync\core\domain\stocktake\adapter\port.py`：新增清单查询端口；IRecognizerPort 未改。
- `D:\desktop\vs\booksync\BookSync\booksync\core\domain\stocktake\service\query_service.py`：按有效最近处置决定待核查/已处理，校验轮次与面、分页。
- `D:\desktop\vs\booksync\BookSync\booksync\core\domain\stocktake\service\scan_service.py`：无码采用合法手填；冲突保留两个值等待确认；原码宽/多码门槛不变。
- `D:\desktop\vs\booksync\BookSync\booksync\core\infrastructure\storage\repo.py`：查询本轮 done 拍摄、有核查历史的书与有效处置事实，按架/面/列/行/x 排序。
- `D:\desktop\vs\booksync\BookSync\booksync\core\trigger\http\query_controller.py`：GET /api/v1/field-checks。
- `D:\desktop\vs\booksync\BookSync\booksync\core\trigger\http\scan_controller.py`：接收 manual_code，非法手填返回 400。
- `D:\desktop\vs\booksync\BookSync\booksync\web\m.html`：上传前填格号、每张被拒卡片独立救回、显示时间、现场核查入口。
- `D:\desktop\vs\booksync\BookSync\booksync\web\v2\assets\api.js`：核查数据翻译、改号/确认/撤销请求。
- `D:\desktop\vs\booksync\BookSync\booksync\web\v2\field.html`：手机现场核查页，按面筛选、分页、查看已处理及撤销。
- `D:\desktop\vs\booksync\BookSync\docs\team\verify_a.py`：临时 SQLite + HTTP 验证；--serve 提供隔离 UI 验证服务。
- `D:\desktop\vs\booksync\BookSync\docs\team\a_signal_probe.py`：只读现有真值的逆序信号探针。
- `D:\desktop\vs\booksync\BookSync\HANDOFF.md`：按用户开工规则同步 A 的状态及尚未完成的验收；没有清理旧章节。
- `D:\desktop\vs\booksync\BookSync\docs\team\交付-A.md`：本交付和取证结论。

## 2. 怎么验的

- `python tests/test_architecture.py`：63 文件通过。
- `$env:PYTHONUTF8='1'; python tests/test_domain_rules.py`：20 条通过。默认 GBK 会在打印 ✓ 时失败，设置 UTF-8 后通过；不是业务测试失败。
- `python docs/team/verify_a.py`：临时 SQLite 集成验证通过，无需第三方；缺 HTTP 库则明确 SKIP。
- `D:/conda/python.exe docs/team/verify_a.py`：含 HTTP 验证通过（该环境已有 FastAPI/httpx/multipart）。
- 隔离测试覆盖：无码+合法手填入队；无码不填拒绝；不存在格号 400；条码冲突保留两个值、采用手填救回；有码不填；130px 仍拒绝；多码仍拒绝；改号持久化及 `/scans/{id}` corrected_call_no；撤销恢复 unreadable；superseded 不进清单。
- 真图 `data/book/25A3-2.jpg` 的原始字节通过 POST /scans + manual_code 入队。**条码使用替身，未运行 OCR；不等于真图识别验收通过。**
- `node --check booksync/web/v2/assets/api.js` 通过；m.html、field.html 的内联 script 提取后 node --check 通过。
- `D:/conda/python.exe docs/team/verify_a.py --serve` 提供 http://127.0.0.1:8766/v2/field.html ，临时库/测试书，不是现场数据。浏览器 390×844 验证：scrollWidth=390，innerWidth=390；改号 Z877→Z878 后刷新，勾选显示已处理仍显示 Z878；撤销后回到 Z877、待核查=1；console error/warn=[]。
- 已自查所有 diff；没有改 schema、引擎、重拍 finish 规则或 B 的页面。新 SQL 仅在 repo.py。

任务 3：`python docs/team/a_signal_probe.py`。样本为仓库真值 34B-5-2 的 32 条有号记录，**不是当前引擎预测输出**。

| 信号 | 标出数 | 确认 OCR 真错 | 误报 | precision / recall |
|---|---:|---|---|---|
| 相邻索书号逆序，标两端 | 2 对 / 4 本（23/24、29/30） | 无当前预测可判 | 真实书序逆序也命中，无法计 OCR 误报 | N/A / N/A |
| conf < 0.99 | 当前样本无置信度；任务卡历史为 44/148 | 未复核 | 未知 | N/A / N/A |
| 同格分类号少数派 | 未做阈值实验，J 格天然跨类，不能直接把少数派判错 | 未知 | 未知 | N/A / N/A |

**结论：不上界面，不选上线阈值。** 只靠完整性不能判对；逆序可以当人工核查线索，但本真值会标 4 本/格，且不代表 OCR 错。任务卡 I 类历史的 1/1 仅是已知一例命中，不能据此声称 precision=100% 或 recall=100%。需要当前输出+独立逐本错误标注，之后再测置信度与序列的组合或疑点重读。未用馆方清单作格级判据。

任务 4：结论 **原口述现象未复现**。

1. 静态证据：旧 m.html 的 lastRejected 是全局唯一值，所有救回都 PATCH 该值；连续两张 rejected 后无法指定第一张。这是确定的卡片归属风险，但不能证明当时的 2-3/2-4 就由此导致。本次每卡闭包绑定返回的 scan_id，避免救错卡。
2. 多码分支：默认 require_single_code=True，两个合法格位码先走 MULTI_BARCODE 拒绝，根本不会走 max(width)。任务卡所说“多个码取最宽”只在关闭单码门槛时成立。本次未改这条规则。缺 zxingcpp，未对 1.jpg 和 8% 裁剪复解码，不能声称裁剪一定排除上格码。
3. 当前检出没有 data/runtime 库，无法取当时扫描的首尾读数和格位关系，不能排除拍错格或手填错误。README 的四格对照是历史证据，不能冒充这次复测。

2026-11-04 补测：隔离 HTTP 环境验证现场核查两页的格号顺序，以及单本确认后待核查数下降、撤销后恢复。仓库已有 spine ONNX 权重，当前环境仍缺 zxingcpp、PaddleOCR 和 ONNX Runtime，依赖安装预检未找到匹配包，真图 OCR 尚未复测。

## 3. 没做完的、卡在哪

- P0 功能已实现并用 SQLite/HTTP/手机浏览器测试；**真实条码解码→OCR→读出书的端到端验收未完成**。默认 Python 缺 FastAPI/cv2/zxingcpp/PaddleOCR；现有 conda 可做 HTTP，但缺 zxingcpp/PaddleOCR，且没有运行库与分割权重。尝试 pip 安装两种网络配置都失败，未改系统代理设置。
- P1 已给出保守不上的结论和可复跑真值探针；无法提供有效的预测 precision/recall，表中明确 N/A，不伪造数字。
- P2 历史归属取证只完成静态分支排查；真图复解码、历史库比区间未完成。
- B 的笔记尚不存在，无法交叉 review。请 B 在 review.html / side.html 加入口：`/v2/field.html?round_id=<轮次>&side=<面号>`；不带参数默认当前轮/全部面。A 已在拍摄页增加入口。
- 未领任务池，未改 failed 重试或重拍优先规则。
- 按用户本轮提供的 AGENTS 要求更新 HANDOFF；任务卡要求不动 HANDOFF 与该要求冲突，优先遵守用户直接指令。

## 4. 发现的坑 / review 结论

- 多码默认拒绝，与任务卡中“多个取最宽”的描述不完全一致，不能凭此猜测格号串位。
- 核查列表只看当前 done，旧 superseded 的处置保留历史而不显示；识别中仍有旧 done 时按既有 done 口径展示旧清单，未改变系统当前拍摄选择规则。
- 清单接口响应分页，内部一次查本轮有 unreadable 历史的读数以在 service 决定有效状态；超大历史量尚未压测。
- 处理后的书从默认列表消失；勾选“同时显示已处理”才可找到并撤销，刷新不会丢数据库中的改号。
- 手填冲突值以 rejected 原因文字保存在现有字段，并在本张卡片的输入框中保留；不加表字段。用现有 MULTI_BARCODE 表示来源冲突，文案明确两者含义，未改枚举/动作类型。
- 没有默认猜下一格；拍每张时人工可见地填写，防止静默归错格。200px 门槛保持。

建议拆两次提交：① 手填与卡片绑定：scan_service、scan_controller、m.html；② 现场核查接口/页面与验证文档：其余本会话文件。提交信息：`让无码拍摄直接入队并将救回绑定到照片` / `让现场核查跨格处理并保留可撤销记录`。等负责人说“提交”后执行，永不 push。
