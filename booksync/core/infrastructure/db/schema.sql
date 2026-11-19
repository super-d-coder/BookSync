-- BookSync · 表结构（2026-10-25 冻结）
--
-- 两组：
--   位置组  floors / stacks / sides / cells          物理世界的描述，几乎不变
--   事实组  rounds / scans / observations / actions   流水，只追加
--
-- 层级：楼层 → 架 → 面 → 列 → 行(格)
-- 条码 34B-5-2 = 34 架 · B 面 · 第 5 列 · 第 2 行
--
-- 冻结依据：docs/refactor/02-数据库设计.md
-- 变更规则：字段结构改动必须回到设计文档评审；加索引、加数据可以。

PRAGMA foreign_keys = ON;

-- ══════════════════════════════════════════════════════
-- 位置组
-- ══════════════════════════════════════════════════════

-- 楼层。只有 3、4 两层有书架；5 层未装修，不建记录。
-- 「未开放」是楼层的属性，不是每个架的属性 —— 将来开放改一行即可。
CREATE TABLE IF NOT EXISTS floors (
  floor   INTEGER PRIMARY KEY,
  opened  INTEGER NOT NULL DEFAULT 1 CHECK (opened IN (0,1)),
  note    TEXT
);

-- 架。stack_no 用整数：阅读链按它排序，字符串会把 '10' 排到 '9' 前面。
-- 架号跨楼层连续（1..34 在 4 楼，35..65 在 3 楼），条码不含楼层也不会撞。
CREATE TABLE IF NOT EXISTS stacks (
  stack_id INTEGER PRIMARY KEY,
  stack_no INTEGER NOT NULL UNIQUE,
  floor    INTEGER REFERENCES floors(floor),
  note     TEXT
);

-- 面。A/B 是同一书架的正反面。读序固定：A 面末格 → B 面 1-1，不镜像。
-- 不设 order_dir：馆长确认「格内从左到右递增」，这是全局约定，不是每面的属性。
-- 不设 chain_prev_id：链 100% 等于 ORDER BY stack_no, code，纯冗余。
CREATE TABLE IF NOT EXISTS sides (
  side_id  INTEGER PRIMARY KEY,
  stack_id INTEGER NOT NULL REFERENCES stacks(stack_id),
  code     TEXT NOT NULL CHECK (code IN ('A','B')),
  note     TEXT,
  UNIQUE (stack_id, code)
);

-- 格 = 一行 = 一个物理清点单元（≈25~30 本）。
-- code 由层板条码直接解出；这份表是全集（6417 条），不是"发现式"增长。
-- 不设 origin：条码只会解出表里已有的格位，不存在"发现新格位"这条路径。
CREATE TABLE IF NOT EXISTS cells (
  cell_id  INTEGER PRIMARY KEY,
  side_id  INTEGER NOT NULL REFERENCES sides(side_id),
  col_no   INTEGER NOT NULL,               -- 编号第 2 段
  row_no   INTEGER NOT NULL,               -- 编号第 3 段
  code     TEXT NOT NULL UNIQUE,           -- '34B-5-2'
  -- 防止手工插进 '34b-5-2' 这种：码必须是大写、且形如 X-Y-Z
  CHECK (code = UPPER(code) AND code LIKE '%-%-%'),
  UNIQUE (side_id, col_no, row_no)
);

CREATE INDEX IF NOT EXISTS idx_cells_side ON cells(side_id, col_no, row_no);

-- ══════════════════════════════════════════════════════
-- 事实组
-- ══════════════════════════════════════════════════════

-- 轮次。「建轮」=「开始」，只有 open / closed 两态。
-- 两态与 closed_at 必须一致：open 时不许有 closed_at，closed 时必须有。
CREATE TABLE IF NOT EXISTS rounds (
  round_id   INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,                -- '2026-10 全面清点'
  status     TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  started_at TEXT NOT NULL,
  closed_at  TEXT,
  note       TEXT,
  CHECK ((status = 'open'   AND closed_at IS NULL)
      OR (status = 'closed' AND closed_at IS NOT NULL))
);

-- 同一时刻只允许一个 open 的轮次：否则前端不知道该往哪个轮里写 scan。
CREATE UNIQUE INDEX IF NOT EXISTS idx_round_one_open
ON rounds(status) WHERE status = 'open';

-- 一次拍摄。这张表同时也是识别队列（status='queued' 的那些行）。
--
-- status 流转：
--   提交 → 解条码
--      ├ 成功  → queued → running → done
--      ├ 失败  → rejected（可手输条码救回 → queued）
--      └ 异常  → failed
--   done 被同格重拍取代 → superseded（历史保留，不删）
--
-- cell_id 允许 NULL 只为了 rejected：被拒的常见原因就是解不出条码。
CREATE TABLE IF NOT EXISTS scans (
  scan_id        INTEGER PRIMARY KEY,
  round_id       INTEGER NOT NULL REFERENCES rounds(round_id),
  cell_id        INTEGER REFERENCES cells(cell_id),
  manual_cell_id INTEGER REFERENCES cells(cell_id),
  operator       TEXT,                     -- 谁拍的；拍摄质量能追到人
  captured_at    TEXT NOT NULL,
  image_path     TEXT NOT NULL,
  image_sha256   TEXT NOT NULL,            -- 引擎缓存键 + 防重复上传
  status         TEXT NOT NULL DEFAULT 'queued' CHECK (status IN
                 ('queued','running','done','failed','rejected','superseded')),
  attempts       INTEGER NOT NULL DEFAULT 0,   -- worker 崩溃后重试
  locked_at      TEXT,                     -- 领取时间，超时回收
  reject_reasons TEXT,                     -- JSON：[{"code","message"}]，仅 rejected
  error          TEXT,                     -- 系统故障，仅 failed
  elapsed_ms     INTEGER,
  CHECK (status = 'rejected' OR cell_id IS NOT NULL),
  CHECK (status != 'rejected' OR reject_reasons IS NOT NULL),
  CHECK (status != 'failed'   OR error IS NOT NULL),
  UNIQUE (round_id, image_sha256)
);

CREATE INDEX IF NOT EXISTS idx_scans_queue ON scans(status, scan_id);
CREATE INDEX IF NOT EXISTS idx_scans_cell  ON scans(cell_id, scan_id);
CREATE INDEX IF NOT EXISTS idx_scans_round ON scans(round_id, status);

-- 「同一轮同一格只有一条 done」——由数据库保证，不靠应用层自觉。
-- 重拍时应用层必须先把旧的 done 改成 superseded，否则这里会直接拒绝写入。
CREATE UNIQUE INDEX IF NOT EXISTS idx_scans_one_done
ON scans(round_id, cell_id) WHERE status = 'done';

-- 读数：一次拍摄里的一本书。只追加，永不修改。
-- 没有 cell_id（从 scans 推）、没有 seq（是 x 的派生，且假设"一本不漏"，实测会错位）。
CREATE TABLE IF NOT EXISTS observations (
  obs_id       INTEGER PRIMARY KEY,
  scan_id      INTEGER NOT NULL REFERENCES scans(scan_id),
  x            REAL NOT NULL,              -- 图片横坐标，唯一锚点
  cls_raw      TEXT,                       -- 分类号原文，不可改
  cls_conf     REAL,
  cutter_raw   TEXT,                       -- 种次号原文
  cutter_conf  REAL,
  -- 卷次原文，如 '(27)'、'(1)1'。书标上那一行，不是册次。
  -- 只用于展示/去架子找书；不进 call_no、不参与对账（比对两边都剥括号内容）。
  volume_raw   TEXT,
  title_raw    TEXT,                       -- 书名原文（引擎读的，多数不准）
  alternatives TEXT,                       -- JSON：歧义候选，给前端点选
  -- 这本书在原图上的四边形，JSON [[x,y]×4]（原图像素，顺时针）。
  -- spine 引擎给；real 引擎没有 → NULL，前端必须能降级。
  outline      TEXT,
  -- 这本书**读到的全部文字**，JSON [[x,text,score],...]，原文不做解释。
  -- 用途只有一个：复核页把"周围还读到了什么"摊开给人看。
  -- **不参与任何自动判断**（不进 call_no、不比对账、不参与错架判定）。
  -- 2026-11-07 加：实测 23B-10-2 有 5 本读到 JOOOL/JOOOB 却没落库，
  -- 界面显示"读不出"，人以为系统没看见 —— 详见 02-数据库设计.md。
  fragments    TEXT,
  -- 来源：'ocr' = 引擎读出来的；'manual' = 人补录的（漏读那几本）。
  -- 两种都允许删除：补录的（补错了）、识别的（**多识别** —— 架子/缝隙/异物被当成书，
  -- 架上根本没有这条，改号只会造假号）。删除按白名单放行，见 repo.delete_observation。
  source       TEXT NOT NULL DEFAULT 'ocr'
);

-- 不加 UNIQUE(scan_id, x)：x 是浮点坐标，两条极近的记录会让整次扫描回滚。
CREATE INDEX IF NOT EXISTS idx_obs_scan ON observations(scan_id, x);

-- 人工处置：只追加。撤销 = 追加一条 revoke，不删历史。
--
-- 两种整格级结论（obs_id 为空）：
--   confirm  这一格看完了（本格有书）
--   empty    这一格确实是空的 —— **不需要拍摄证据**，人眼确认即可
--
-- 2026-10-30 修订：`scan_id` 改为可空、新增 `cell_id` / `round_id`。
-- 原来「空架」必须挂在一条拍摄记录上，可**从没拍过的格子根本没有 scan**，
-- 那条结论就无处可落 —— 只好逼人去拍一张空照片，纯属浪费。
-- 现在：有拍摄的结论仍用 scan_id（cell / round 都从 scan 推，**不重复存**）；
-- 只有"没拍过就确认它空"的结论才写 cell_id + round_id，scan_id 为空。
-- 派生能推出来的绝不另存 —— 这条原则没破。
CREATE TABLE IF NOT EXISTS actions (
  action_id         INTEGER PRIMARY KEY,
  scan_id           INTEGER REFERENCES scans(scan_id),   -- NULL：没拍就下的整格结论
  cell_id           INTEGER REFERENCES cells(cell_id),   -- 仅"没拍就下结论"时填
  round_id          INTEGER REFERENCES rounds(round_id), -- 同上：这条结论属于哪一轮
  obs_id            INTEGER REFERENCES observations(obs_id),  -- NULL = 整格级动作
  type              TEXT NOT NULL CHECK (type IN
                    ('confirm','correct','wrong_shelf','unreadable','reshelved',
                     'empty','deleted','revoke')),
  corrected_call_no TEXT,                  -- 仅 correct / wrong_shelf 时有值
  operator          TEXT,                  -- 谁判的
  at                TEXT NOT NULL,
  note              TEXT,
  revokes           INTEGER REFERENCES actions(action_id),
  -- 没有 scan 的行只能是「整格 + 空架结论（或撤销它）」，别的都不许；
  -- 而且必须带 cell_id + round_id，否则说不清是哪一格、哪一轮。
  CHECK (scan_id IS NOT NULL
         OR (cell_id IS NOT NULL AND round_id IS NOT NULL
             AND obs_id IS NULL AND type IN ('empty','revoke')))
);

CREATE INDEX IF NOT EXISTS idx_actions_obs  ON actions(obs_id, action_id);
CREATE INDEX IF NOT EXISTS idx_actions_scan ON actions(scan_id, action_id);
CREATE INDEX IF NOT EXISTS idx_actions_cell ON actions(cell_id, action_id);
