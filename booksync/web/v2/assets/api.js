/* BookSync · 前端数据层（接真后端）
 *
 * 页面只认这里导出的函数，不直接碰接口。队友的界面原样保留，
 * 差异全部在这一层消化 —— 页面代码一行不用改。
 *
 * 契约以**后端 `core/api/schemas.py` 为准**，不是《前端接口约定-v2》。
 * 两边不一样的地方，下面每个函数都有注释说明怎么翻译、以及哪几处后端给不出。
 *
 * 已知给不出的（界面上会显示空/提示，不是 bug）：
 *   · 单本裁剪图 crop_url  —— 后端不产裁剪图，页面按 seq 均分示意（队友已实现退化）
 *   · 错架判定 verdict     —— 我们只做面级范围校验，没有逐本判错架，一律 ok
 *   · 删除（deleted）      —— actions 表没有"这条记录不成立"这个动作，点了会提示暂不支持
 *   · 书级/格级备注 note   —— 没有落点，同理
 * 手动补录 addBook 已落地：写进 observations 一条 `source='manual'` 的读数（见文件末尾）。
 * 这四项要真做，得先改表结构（走 docs/refactor/02 的评审）。
 */

/* 书名的显示口径：清单查到的优先（那是书上真正印的名字），没有就用识别原文。
 * 这是**纯函数**，不改任何状态，三处页面共用，免得各写一遍又各错一遍。 */
function displayTitle(b) {
  if (!b) return '';
  if (b.title_from_catalog && b.title_catalog) return b.title_catalog;
  if (b.title) return b.title;
  // 索书号对上了，但那是一套多卷书（清单里好几个题名）、卷次又没读到 ——
  // `title_of` 按"不猜"的规矩返回 null。这时至少把第一卷 + 卷数摆出来：
  // 留空白等于说"清单里没有这本"，那是假话（实测 I247.59/L520 底下有 5 卷）。
  // 需要推举却没读到书名：**不许拿候选第一条充数**（那会把《迦梨之歌》显示成
  // 《极地恶灵》—— 2026-11-16 现场踩到）。交给 noTitleText 说"没读到书名"。
  if (b.titleMatch === 'no_title') return '';
  const vs = b.title_variants || [];
  if (vs.length) return vs[0] + (vs.length > 1 ? `（共 ${vs.length} 卷）` : '');
  return '';
}
/* 悬停说明：把"识别原文"和"清单题名"都摆出来，谁也别替谁撒谎。 */
function titleTip(b) {
  if (!b) return '';
  const ocr = b.title || '', cat = b.title_catalog || '';
  const vs = b.title_variants || [];
  const how = b.title_match || '';
  if (how === 'picked') {
    return `这套书在清单里有 ${vs.length || '多'} 卷，没读到卷次 —— ` +
           `按你读到的书名《${ocr}》挑了这一卷：${cat}｜请照书标核对`;
  }
  if (how === 'picked_class') {
    return `种次号没读到，只在分类号下按书名挑了最像的：${cat}｜` +
           `请照书标核对（原文：${ocr || '无'}）`;
  }
  if (how === 'no_title') {
    return vs.length ? `没读到书名，清单里这个号有 ${vs.length} 卷：${vs.join(' / ')}`
                     : '没读到书名';
  }
  if (how === 'missing') return ocr ? `清单里没有这个索书号｜识别原文：${ocr}` : '清单里没有这个索书号';
  if (!cat) return ocr;
  if (b.title_from_catalog) {
    return (ocr && ocr !== cat) ? `清单：${cat}｜识别原文：${ocr}` : cat;
  }
  if (ocr === cat) return cat;          // 本来就一样，没什么可解释的
  return `清单里这个索书号是《${cat}》，没自动替换 —— 可能是一套书的不同卷`;
}

window.displayTitle = displayTitle;
window.titleTip = titleTip;

window.API = (() => {
  const MODE = 'http';          // 'mock' | 'http'
  const BASE = '/api/v1';

  // ══════════════════════════════════════════════════════════
  // 面（side）
  //
  // 后端的一轮是**全局**的（6417 格），没有"一面一轮"。
  // 界面是**按面**看的（48 格），所以面由前端记住：
  //   URL 上的 ?side=34A 优先，其次上次选过的，最后默认 34B。
  // ══════════════════════════════════════════════════════════
  const SIDE_KEY = 'booksync_side';
  const DEFAULT_SIDE = '34B';

  function currentSide() {
    try {
      const q = new URLSearchParams(location.search).get('side');
      if (q) {
        localStorage.setItem(SIDE_KEY, q.trim().toUpperCase());
        return q.trim().toUpperCase();
      }
      return localStorage.getItem(SIDE_KEY) || DEFAULT_SIDE;
    } catch (e) {
      return DEFAULT_SIDE;
    }
  }

  function setSide(code) {
    try { localStorage.setItem(SIDE_KEY, String(code).trim().toUpperCase()); } catch (e) { /* 忽略 */ }
  }

  // ══════════════════════════════════════════════════════════
  // 请求
  //
  // 后端出错是 FastAPI 的 `{detail: "中文"}`，页面认的是
  // `{error:{code,message}}`。**不抛异常，一律返回 error 对象** ——
  // 页面里到处是 `if (r.error)`，抛出去就变成没人接的 unhandledrejection。
  // ══════════════════════════════════════════════════════════
  function toError(msg, code = 'HTTP_ERROR') {
    // `httpError` 是**信封标记**，不是业务字段。
    // 必须和 payload 里的 `error` 分开：格详情本身带 `error`（引擎报错原文），
    // 旧代码用 `if (d.error) return d` 判断失败，结果"引擎失败的格"被当成
    // HTTP 错误，整页只剩一个没有文字的提示（2026-10-30 实测踩到）。
    return { error: { code, message: msg }, httpError: true };
  }

  function msgOf(d, status) {
    if (!d) return `请求失败（HTTP ${status}）`;
    if (typeof d.detail === 'string') return d.detail;
    if (Array.isArray(d.detail)) return d.detail.map(x => x.msg || JSON.stringify(x)).join('；');
    if (d.error && d.error.message) return d.error.message;
    return `请求失败（HTTP ${status}）`;
  }

  async function req(path, opt) {
    let r;
    try {
      r = await fetch(BASE + path, opt);
    } catch (e) {
      return toError('连不上后端（服务没起？）', 'NETWORK');
    }
    let d = null;
    try { d = await r.json(); } catch (e) { d = null; }
    if (!r.ok) return toError(msgOf(d, r.status), 'HTTP_' + r.status);
    return d;
  }

  // ══════════════════════════════════════════════════════════
  // 1. 轮次列表
  //    GET /api/v1/rounds  → 我们的轮次是全局的，没有 side
  //    注意：轮次的 done/total 是**全库**口径（6417 格），不是某一个面的。
  //    面级的数在 getSides / getGrid 里，别在这里混着用。
  // ══════════════════════════════════════════════════════════
  async function getRounds() {
    if (MODE === 'mock') return mockRounds();
    const side = currentSide();
    const rs = await req('/rounds');
    if (!Array.isArray(rs)) return rs;

    return {
      side,
      rounds: rs.map(r => ({
        round_id: String(r.round_id),
        name: r.name,
        side,
        status: r.status,
        started_at: r.started_at,
        closed_at: r.closed_at,
        cells_total: r.total_cells,     // 全库 6417
        cells_done: r.done_cells,       // 全库已读完的格数
      })),
    };
  }

  // ══════════════════════════════════════════════════════════
  // 1b. 轮次的新建 / 关轮 / 删除
  //     一轮 = 一次全库清点。同时只能有一个 open。
  //     删除**只对空轮次**有效：里面但凡有一条拍摄或一条处置，后端就回 409 ——
  //     那一轮的数据是清点证据，删了就说不清"当时读到了什么、谁改的号"。
  // ══════════════════════════════════════════════════════════
  async function openRound(name) {
    if (MODE === 'mock') return toError('演示模式不支持建轮次', 'NOT_SUPPORTED');
    const nm = String(name || '').trim();
    if (!nm) return toError('轮次名字不能为空', 'BAD_NAME');
    const r = await req('/rounds', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: nm }) });
    if (r && r.httpError) return r;
    return { round: r };
  }

  async function closeRound(roundId) {
    if (MODE === 'mock') return toError('演示模式不支持关轮', 'NOT_SUPPORTED');
    const r = await req(`/rounds/${roundId}/close`, { method: 'POST' });
    if (r && r.httpError) return r;
    return { round: r };
  }

  async function deleteRound(roundId) {
    if (MODE === 'mock') return toError('演示模式不支持删轮次', 'NOT_SUPPORTED');
    const r = await req(`/rounds/${roundId}`, { method: 'DELETE' });
    if (r && r.httpError) return r;
    return { ok: true };
  }

  // ══════════════════════════════════════════════════════════
  // 2. 格级列表（管理端主视图）
  //    GET /api/v1/grid?side=34B&round_id=&state=&q=&sort=
  //    返回的 cells 用 cell_code，这里翻成界面要的 cell_id
  // ══════════════════════════════════════════════════════════
  async function getGrid({ round_id = null, state = 'all', q = '', sort = 'asc' } = {}) {
    if (MODE === 'mock') return mockGrid({ round_id, state, q, sort });
    const side = currentSide();
    const qs = new URLSearchParams({ side, state, q, sort });
    if (round_id) qs.set('round_id', round_id);
    const d = await req('/grid?' + qs.toString());
    if (d.httpError) return d;

    return {
      round_id: String(d.round_id),
      side_code: d.side_code,
      stats: d.stats,
      cells: (d.cells || []).map(c => ({
        cell_id: c.cell_code,          // 界面到处拿它当 ID
        row: c.col,                    // 后端的 col 是"第几列"，界面叫 row
        layer: c.row,                  // 后端的 row 是"第几层"，界面叫 layer
        state: c.state,
        note: '',                      // 备注没有落点
        book_count: c.book_count,
        done_count: c.done_count,
        misplaced_count: 0,            // 没有逐本错架判定
        range: null,                   // 格级索书号区间没有
        shot_at: c.captured_at,
        scan_id: c.scan_id,
        capture_count: c.capture_count,
        pending_count: c.pending_count,
        cell_empty: !!c.cell_empty,     // 人确认过「这格确实是空的」
      })),
    };
  }

  // ══════════════════════════════════════════════════════════
  // 2b. 面级列表（轮次 → 面 → 格 的第一层）
  //     GET /api/v1/sides  → 130 个面的进度 + 对账
  //     GET /api/v1/sides/{code} → 这一面缺哪些、多哪些
  // ══════════════════════════════════════════════════════════
  const SIDE_STATUS = {
    // 文案只说**清点进度**，不掺对账能力：拍完就是拍完，有没有馆方清单是另一回事
    // （2026-11-05 负责人：拍完的面要标绿、能一眼看出来）。
    unshot: '没拍',
    partial: '拍到一半',
    reconciled: '已拍完',
    no_catalog: '已拍完 · 无清单',
  };

  async function getSides(roundId) {
    if (MODE === 'mock') return { sides: [], totals: {}, catalog_source: '' };
    const qs = roundId ? '?round_id=' + encodeURIComponent(roundId) : '';
    const d = await req('/sides' + qs);
    if (d.httpError) return d;
    return {
      round_id: d.round_id,
      catalog_source: d.catalog_source,
      totals: d.totals,
      sides: (d.sides || []).map(s => ({
        side_code: s.side_code,
        floor: s.floor,
        // 格一级的"第几列"在面号里，面只按架号排
        cells_total: s.cells_total,
        cells_done: s.cells_done,
        cells_reviewed: s.cells_reviewed,
        state: s.status,               // unshot / partial / reconciled / no_catalog
        state_label: SIDE_STATUS[s.status] || s.status,
        has_catalog: s.has_catalog,
        catalog_titles: s.catalog_titles,
        read_titles: s.read_titles,
        read_volumes: s.read_volumes,
        pending: s.pending,
        diff: s.diff,
      })),
    };
  }

  async function getSideDetail(sideCode, roundId) {
    if (MODE === 'mock') return { missing: [], extra: [] };
    const qs = roundId ? '?round_id=' + encodeURIComponent(roundId) : '';
    const d = await req('/sides/' + encodeURIComponent(sideCode) + qs);
    if (d.httpError) return d;
    return d;
  }

  // ══════════════════════════════════════════════════════════
  // 3. 单格详情
  //    GET /api/v1/cells/{code}  → ScanDetailOut（readings 已按 x 排序）
  // ══════════════════════════════════════════════════════════
  async function getCell(cellId, roundId = null) {
    if (MODE === 'mock') return mockCell(cellId, roundId);
    const qs = roundId ? `?round_id=${encodeURIComponent(roundId)}` : '';
    const d = await req(`/cells/${encodeURIComponent(cellId)}${qs}`);
    if (d.httpError) return d;
    return mapCell(d);
  }

  // 单次拍摄的详情（复核页 ?scan= 用）。
  // 和 getCell 的返回形状一样 —— 页面代码不用分叉，只是换了数据源。
  async function getScan(scanId) {
    if (MODE === 'mock') return toError('mock 模式不支持按 scan_id 打开', 'NOT_SUPPORTED');
    // 「已删除」的读数**照样返回**（`action_type='deleted'`），页面把它们画成灰行 ——
    // 记录留在库里，人得看得见才谈得上撤销。它们不进本数，那是前端按 `deleted` 排除的。
    const d = await req(`/scans/${encodeURIComponent(scanId)}`);
    if (d.httpError) return d;
    return mapCell(d);
  }

  // 这一格的全部处置（含"没拍就置空"的整格结论）。撤销只能靠 action_id。
  async function getCellActions(cellId, roundId = null) {
    if (MODE === 'mock') return [];
    const qs = roundId ? `?round_id=${encodeURIComponent(roundId)}` : '';
    const d = await req(`/cells/${encodeURIComponent(cellId)}/actions${qs}`);
    return Array.isArray(d) ? d : (d.httpError ? d : []);
  }

  // 后端 action_type → 界面的书级三态。unreadable 不算处理完：
  // 人只是标了"看不清"，这本书在哪还没有结论。
  const FINISHED = new Set(['confirm', 'correct', 'wrong_shelf', 'reshelved']);

  function mapCell(d) {
    // 一格常读到 50+ 段文字，其中一半是"园水""人民"这种书名碎片 —— 它们不是书。
    // 混进表格会让人对着"园水"发呆（这是哪本书？），所以只留有索书号的，
    // 碎片单独计数（HANDOFF §6「碎片不能进对照表」）。
    // 例外：人工给它补了号的，那是书，必须留。
    const raw = d.readings || [];
    // 例外二：**看不清 · 待核查**补进来的书也没有号（cls_raw 为空 → orphan=true）。
    // 它必须留在列表里 —— 本数已经加了（stats 里算），列表里却看不见，
    // 人就以为"补了个空"，回头找不到这本、也导不进去架子清单。
    // 碎片是 `source='ocr'`；人补的一律 `manual`，用来源区分，别看有没有号。
    // 例外一：**已删除**的行必须留下 —— 它状态是"已删除"，不是"不存在"：
    // 记录还在库里，人要看得见才谈得上撤销。它不进本数（下面 liveBooks 排除了它）。
    //   （不写这条的话，多识别那种"架子被当成书"的读数正好也没有号 → 会被当碎片滤掉，
    //     删完就像凭空消失，2026-11-16 实测就是这么被误解的。）
    const usable = raw.filter(r => !r.orphan || r.corrected_call_no
                                   || r.source === 'manual' || r.action_type === 'deleted');
    const nOrphan = raw.length - usable.length;

    const books = usable.map((r, i) => {
      const handled = FINISHED.has(r.action_type);
      // 这本书要不要人去看？**读不全且没有给出任何结论**才要。
      //   读全            → 系统默认对，不用看
      //   有处置          → 已给结论（含「读不出」＝攒到第 3 趟去架子）
      //   读不全且没人动  → 唯一需要人看的
      // 「已删除」也是给了结论（这一条不成立），不能算"还没人看" ——
      // 否则删掉的条目会一直挂在待看里，那一格永远点不了「这一格看完了」
      // （2026-11-16 现场：删了 3 条，提示"还有 3 本读不全"）。
      const needsReview = !r.complete && !handled
          && r.action_type !== 'unreadable' && r.action_type !== 'deleted';
      return {
        // book_id 要能反解出 scan_id + obs_id —— updateBook 只拿到这一个字符串
        book_id: `s${d.scan_id}o${r.obs_id}`,
        // 单独给一份 obs_id：补录时要告诉后端"插在哪一本之后"（读不全的书在架上有位置，
        // 一律补到末尾会让核对顺序整体错位）。别让页面去正则拆 book_id —— 拆错了不会报错。
        obs_id: r.obs_id,
        capture_id: `s${d.scan_id}`,
        seq: i + 1,
        // 人改过号就显示人改的；call_no 永远是引擎原文，不能拿去显示。
        // corrected_call_no 与 action_type 解耦：改完再点确认，号也要留住。
        call_no: r.corrected_call_no || r.call_no || '',
        // 卷次：**只有引擎读出来的才单独给**。人改过的号是一整串
        // （他自己可能写了 `J657.32/Z332 (1)`），再拼一次就重复了。
        volume: r.corrected_call_no ? '' : (r.volume || ''),
        // 引擎原文（未被人改过的两段）。**只用于对照** —— 显示永远走 call_no
        // （人改过的优先）。复核页的「读到的原文」靠它把已在号里的那几块淡掉。
        cls: r.cls || '',
        cutter: r.cutter || '',
        ocr_call_no: r.call_no || '',
        title: r.title || '',
        // 题名反查：后端按索书号去馆藏清单里查到的书名。
        // `title_from_catalog` 为 true 才能直接显示 —— 否则只当提示（同一索书号下是一套书的不同卷时，
        // 清单只有其中一卷的名字，照抄会把整排标成同一本）。
        title_catalog: r.title_catalog || '',
        title_from_catalog: !!r.title_from_catalog,
        // 书名是怎么来的（2026-11-16 四条规则）：
        //   exact        号命中，直接用（不考虑卷次）
        //   picked       一号多卷、没读到卷次 → 用读到的书名**推举**了最像的一卷
        //   picked_class 缺种次号 → 在该分类号下所有号里**推举**
        //   no_title     需要推举但没读到书名（不猜）
        //   missing      清单里没这个号 → 显示「没查到索书号」
        title_match: r.title_match || '',
        // 一个索书号对应好几个题名（一套多卷书）时，后端把候选全给过来。
        // 识别没读到书名 + 卷次也没读到的时候，界面靠它至少能显示"第一卷（共 5 卷）"。
        title_variants: r.title_variants || [],
        // 'ocr' = 引擎读的；'manual' = 人补录的。两种都能删（2026-11-16 起）：
        // 补录的（补错了）、识别的（多识别 —— 架子/缝隙/异物被当成书）。
        // 注意别在这儿再写一个 source 键 —— 对象字面量里后写的会盖掉前面的，
        // 之前就有一行 `source: r.orphan ? 'orphan' : 'ocr'` 把补录标记吃掉了。
        source: r.source || 'ocr',
        // 被标成「已删除」的读数（`action_type='deleted'`）。后端照样返回它，
        // 页面画成灰行、不进本数；要恢复就按 U（撤销 = 再追加一条 revoke）。
        deleted: r.action_type === 'deleted',
        orphan: !!r.orphan,
        // 号是**猜出来的**时候，后端把修复前的原文放在这里（如 `JOOOL`）。
        // 猜的号照样参与对账（主人 2026-11-07：错了也比空着好），
        // 但界面必须标「待确认」，绝不能显示成"正确"。
        alternatives: Array.isArray(r.alternatives) ? r.alternatives : [],
        guessed: Array.isArray(r.alternatives) && r.alternatives.length > 0,
        status: needsReview ? 'pending' : 'done',
        complete: !!r.complete,
        needsReview,
        note: '',
        verdict: 'ok',              // 没有错架判定，不要伪造
        confidence: Math.min(
          r.cls_conf == null ? 1 : r.cls_conf,
          r.cutter_conf == null ? 1 : r.cutter_conf),
        crop_url: null,             // 后端不产裁剪图，页面会退化成按 seq 均分
        x: r.x,
        w: null,
        // 这本书在原图上的四边形（4 点，原图像素）。spine 引擎给；
        // real 引擎 / 老数据是 [] → 页面必须降级成旧的竖线 + 经验黄框。
        outline: Array.isArray(r.outline) ? r.outline : [],
        // 这本书**读到的全部文字**（原文，不参与任何判定）。
        // 读不全的时候摊开给人看：引擎常常已经读到了，只是形状不合规则
        // （实测 23B-10-2：真值 J000L 被读成 JOOOL，三次重试都一样）。
        // 老数据是空数组 → 页面按「没有原文可看」降级。
        fragments: Array.isArray(r.fragments) ? r.fragments : [],
        actionType: r.action_type || null,        // 界面全用 camelCase，别混
        correctedCallNo: r.corrected_call_no || null,
      };
    });

    // 「已删除」的不进本数、不进待办（记录还在 books 里，供界面画灰行和撤销）。
    const liveBooks = books.filter(b => !b.deleted);
    const nPending = liveBooks.filter(b => b.status === 'pending').length;
    const nDone = liveBooks.length - nPending;

    // 格状态：详情接口没有网格的 stats，就地推一遍，**口径必须与后端
    // `domain/stocktake/service/query_service.cell_state` 一致**：
    // 绿 = 人点过整格结论（看完 / 空架）+ 没有要人看的书。
    // 曾经把「系统默认正确」的书也算成 pending，结果按钮永远变不了「已看完」。
    let state;
    // 顺序必须与后端 `query_service.cell_state` 一模一样：
    // 识别中 → 空架结论 → 没拍过 → 异常 → 已处理 / 待处理。
    if (d.status === 'queued' || d.status === 'running') {
      state = 'processing';
    } else if (d.cell_empty && nPending === 0) {
      // 人眼确认过空架：这条结论压过"照片被拒/引擎失败"——
      // 照片没拍成不代表架子不空，记录还在库里可审计。
      state = 'processed';
    } else if (d.status === 'unshot') {
      state = 'unshot';
    } else if (d.status !== 'done') {
      state = (d.status === 'rejected' || d.status === 'failed') ? 'error' : 'pending';
    } else if (d.reviewed && nPending === 0) {
      state = 'processed';
    } else {
      state = 'pending';
    }

    return {
      cell: {
        cell_id: d.cell_code || '',
        path: d.cell_path || '',
        state,
        note: '',
        shot_at: d.captured_at || null,
        image_url: d.image_url || null,
        capture_count: 1,           // 详情接口不带次数，只有网格有
        range: null,
        scan_id: d.scan_id,
        // 识别失败的原因（引擎报错）。不带上它，复核页只能笼统说"图可能是空的"，
        // 而"引擎挂了"和"拍糊了"是两种完全不同的处置（重启 vs 重拍）。
        error: d.error || '',
        status: d.status,
        // 人确认过「这一格确实是空的」。**不能靠"0 本 + 已处理"去推** ——
        // 0 本也可能是拍糊了还没人管（那时是 pending），两者界面必须分开说。
        empty: !!d.cell_empty,
      },
      stats: {
        books_total: liveBooks.length,
        books_done: nDone,
        books_pending: nPending,
        // 标成「已删除」的条数：**不进本数**，界面单独说一句「已删 N 条（可显示）」
        books_deleted: books.length - liveBooks.length,
        books_orphan: nOrphan,      // 没归位的碎片，界面上单独说一句
      },
      books,
      reviewed: !!d.reviewed,
      // 被隐藏的"不是书"的读数条数（无号无字、窄到不像书）。数据在库里，
      // 只是后端没返回给前端；页面用它说一句"另有 N 条已隐藏"，免得人以为本数被吃了。
      hidden_noise: d.hidden_noise || 0,
      // 反推的「这一格可能是别的格」建议 —— **只提示，不改数据**。
      // 后端只在证据很硬时才给（票率 ≥80%、有号本数 ≥5、当前格 fit≈0）；
      // null = 没异议，或者更像"区间表过期"。人点按钮才真的改（patchScanCell）。
      cell_suggestion: d.cell_suggestion || null,
    };
  }

  // ══════════════════════════════════════════════════════════
  // 4. 修改索书号
  //    PATCH /books/{id} → POST /scans/{s}/observations/{o}/actions type=correct
  //    书名没有落点：observations.title_raw 是"引擎读到的原文，不可改"
  // ══════════════════════════════════════════════════════════
  async function updateBook(bookId, patch) {
    if (MODE === 'mock') return mockUpdateBook(bookId, patch);
    if (Object.prototype.hasOwnProperty.call(patch, 'title')) {
      return toError('书名暂不支持修改（observations 里的书名是引擎原文，按设计不可改）',
                     'NOT_SUPPORTED');
    }
    const loc = parseBookId(bookId);
    if (!loc) return toError('这本书的 ID 认不出来', 'BAD_ID');
    const callNo = (patch.call_no || '').trim().toUpperCase();
    if (!callNo) return toError('索书号不能为空', 'BAD_CALL_NO');

    const r = await req(
      `/scans/${loc.scanId}/observations/${loc.obsId}/actions`,
      { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'correct', corrected_call_no: callNo,
                               operator: '复核' }) });
    if (r.httpError) return r;
    return { book: { book_id: bookId, call_no: callNo, status: 'done' } };
  }

  function parseBookId(id) {
    const m = /^s(\d+)o(\d+)$/.exec(String(id || ''));
    return m ? { scanId: Number(m[1]), obsId: Number(m[2]) } : null;
  }

  // ══════════════════════════════════════════════════════════
  // 5. 改书级状态
  //    done    → confirm
  //    pending → 撤销那条有效处置（本来就没有处置，等于已经是 pending）
  //    deleted → 没有对应动作
  // ══════════════════════════════════════════════════════════
  async function setBookStatus(bookId, status, note) {
    if (MODE === 'mock') return mockSetBookStatus(bookId, status, note);
    const loc = parseBookId(bookId);
    if (!loc) return toError('这本书的 ID 认不出来', 'BAD_ID');

    if (status === 'deleted') {
      // 删除 = 追加一条 `deleted` 处置，**记录不物理删**（2026-11-16）。
      // 后端把它从本数 / 清单 / 对账 / 识别率里排除；误删就按 U 撤销
      // （撤销 = 再追加一条 revoke，读数原样回到列表里）。
      const r = await req(
        `/scans/${loc.scanId}/observations/${loc.obsId}/actions`,
        { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'deleted', operator: '复核', note: note || null }) });
      if (r.httpError) return r;
      return { book: { book_id: bookId, status: 'deleted' }, cell_state: 'pending' };
    }

    if (status === 'pending') {
      const revoked = await revokeObsAction(loc.scanId, loc.obsId);
      if (revoked && revoked.httpError) return revoked;
      return { book: { book_id: bookId, status: 'pending' }, cell_state: 'pending' };
    }

    const r = await req(
      `/scans/${loc.scanId}/observations/${loc.obsId}/actions`,
      { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'confirm', operator: '复核', note: note || null }) });
    if (r.httpError) return r;
    return { book: { book_id: bookId, status: 'done' }, cell_state: 'pending' };
  }

  /* 标记「待去架子」（书标被挡/破损，人也读不出）。

     不要先撤销旧处置：action_type 取的是**最近一条**，追加一条 unreadable
     自然就盖住了前面的 confirm / correct。
     旧实现是「先 revoke 再写」——第二步一旦失败，这本书就变成"从没处理过"，
     一条已经给过的结论白丢。 */
  async function markUnreadable(bookId, note) {
    if (MODE === 'mock') return mockSetBookStatus(bookId, 'shelf', note);
    const loc = parseBookId(bookId);
    if (!loc) return toError('这本书的 ID 认不出来', 'BAD_ID');
    const r = await req(
      `/scans/${loc.scanId}/observations/${loc.obsId}/actions`,
      { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'unreadable', operator: '复核',
                               note: note || null }) });
    if (r.httpError) return r;
    return { book: { book_id: bookId, status: 'shelf' } };
  }

  /* 撤销某一本的全部有效处置。

     坑：不能只撤最后一条。先点"对"、后来又"改号"，这时候有两条有效记录；
     只撤 correct 的话还剩 confirm，状态依旧是"归位"，看起来像没撤掉。
     必须一条一条撤到干净，才算真的回到"待归位"。

     actions 只追加 —— 撤销不是删记录，是再追加一条 revoke 指向它。 */
  async function revokeObsAction(scanId, obsId) {
    const acts = await req(`/scans/${scanId}/actions`);
    if (!Array.isArray(acts)) return acts;
    const revoked = new Set(acts.filter(a => a.type === 'revoke').map(a => a.revokes));
    const live = acts.filter(a => a.type !== 'revoke' && !revoked.has(a.action_id)
                                  && a.obs_id === obsId);
    for (const a of live) {
      const r = await req(`/scans/${scanId}/actions/${a.action_id}/revoke`,
                          { method: 'POST', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ operator: '复核' }) });
      if (r && r.httpError) return r;
    }
    return { ok: true };
  }

  // ══════════════════════════════════════════════════════════
  // 6. 改格级状态
  //    processed → POST /scans/{id}/review（整格 confirm）
  //    pending   → 撤销那条整格 confirm
  //    后端**不校验**"还有书没处理完"，所以校验放在这里：
  //    否则会出现"里面还有 28 本待归位，格子却写着已处理"。
  // ══════════════════════════════════════════════════════════
  async function setCellStatus(cellId, status, roundId = null) {
    if (MODE === 'mock') return mockSetCellStatus(cellId, status, roundId);

    if (status === 'processed') {
      const qs = roundId ? `?round_id=${encodeURIComponent(roundId)}` : '';
      const d = await req(`/cells/${encodeURIComponent(cellId)}${qs}`);
      if (d.httpError) return d;
      if (!d.scan_id) return toError('这一格还没有识别结果，不能标记处理', 'NO_SCAN');
      // 门槛 = 没有遗留的**疑点**。两种都算：
      //   · 读不全且没人处置的（needsReview）—— 系统不敢认，必须人看
      //   · 人标了「读不出」的 —— 还没有结论
      // 读全的书不算（默认对），碎片不算（不是书）。
      // 漏掉第一种的话，34B-5-2 那 4 本残号会被"这一格看完了"直接放过去。
      // 只挡「读不全且没人处置」的。标了「读不出」**就是处理完了** ——
      // 人已经给出结论（攒到去架子清单，第 3 趟去架子前一次看完），
      // 第 2 趟的"看完"不该被它挡住，否则一格永远绿不了。
      // 注意 d.readings 是后端原始字段（snake_case），跟 mapCell 的输出不一样。
      const books = (d.readings || []).filter(r => !r.orphan || r.corrected_call_no);
      // 「已删除」与「读不出」一样，都是**已经给了结论**，不挡整格确认。
      const pending = books.filter(r => !r.complete
          && r.action_type !== 'unreadable'
          && r.action_type !== 'deleted'
          && !FINISHED.has(r.action_type)).length;
      if (pending > 0) {
        return { error: { code: 'HAS_PENDING',
                          message: `还有 ${pending} 本读不全、还没给结论（对 / 改号 / 去架子）。`,
                          detail: { pending } } };
      }
      const r = await req(`/scans/${d.scan_id}/review`,
                          { method: 'POST', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ operator: '复核' }) });
      if (r.httpError) return r;
      return { cell: { cell_id: cellId, state: 'processed' } };
    }

    // 退回待处理：撤销**所有**整格级结论（confirm 看完 / empty 空架）。
    // 不能只撤一条 —— 先置空又点看完时会有两条，留一条格子在界面上还是"已处理"。
    //
    // 也不用先取 /cells（那条路在"没拍过"的格上拿不到 scan_id）：
    // 格级处置一律走 /cells/{code}/actions，撤销走 /actions/{id}/revoke。
    const acts = await getCellActions(cellId, roundId);
    if (acts && acts.httpError) return acts;
    const revoked = new Set((acts || []).filter(a => a.type === 'revoke').map(a => a.revokes));
    const live = (acts || []).filter(a => (a.type === 'confirm' || a.type === 'empty')
                                  && a.obs_id == null && !revoked.has(a.action_id));
    for (const a of live) {
      const r = await req(`/actions/${a.action_id}/revoke`,
                          { method: 'POST', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ operator: '复核' }) });
      if (r && r.httpError) return r;
    }
    return { cell: { cell_id: cellId, state: 'pending' } };
  }

  // ══════════════════════════════════════════════════════════
  // 6b. 置空：这一格确实是空的
  //     有**认完的**拍摄 → POST /scans/{id}/empty（能核对"真的 0 本"）
  //     没拍过 / 拍摄被拒或失败 → POST /cells/{code}/empty（人眼确认，不需要拍摄证据）
  //     门槛都在后端；前端只负责走对哪条路、把话说清楚。
  // ══════════════════════════════════════════════════════════
  async function markEmpty(cellId, roundId = null) {
    if (MODE === 'mock') return mockSetCellStatus(cellId, 'processed', roundId);
    const qs = roundId ? `?round_id=${encodeURIComponent(roundId)}` : '';
    const d = await req(`/cells/${encodeURIComponent(cellId)}${qs}`);
    if (d.httpError) return d;
    // 判断依据是**这条拍摄有没有认完**，不是"有没有 scan_id"：
    // 被拒/失败的照片也有 scan_id，但走 scan 那条会被后端以"没识别完"拒掉 ——
    // 而那种格子恰恰是最需要"人眼确认空架"的（拍不出码不等于架子不空）。
    const r = (d.scan_id && d.status === 'done')
      ? await req(`/scans/${d.scan_id}/empty`,
                  { method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ operator: '复核' }) })
      : await req(`/cells/${encodeURIComponent(cellId)}/empty${qs}`,
                  { method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ operator: '复核' }) });
    if (r.httpError) return r;
    return { cell: { cell_id: cellId, state: 'processed', empty: true } };
  }

  // ══════════════════════════════════════════════════════════
  // 7. 上传识别（拍摄页）
  //    POST /api/v1/scans   multipart: image
  //    注意：我们的提交**只解条码 + 入队**，识别在后台线程跑。
  //    所以 books_total 恒为 0 —— 这是异步，不是失败。
  // ══════════════════════════════════════════════════════════
  async function createCapture(blob, opts) {
    if (MODE === 'mock') return mockCreateCapture(blob);
    const o = opts || {};
    const fd = new FormData();
    fd.append('image', blob, 'cell.jpg');
    // 2026-11-07：**没有条码的架子全靠人给格号**。
    // 以前这里只传图，于是没条码的格一律被判 NO_BARCODE 拒收 ——
    // 而现场要测的那批架子压根没贴条码。manual_code 就是"我拍的这一格"，
    // 后端会拿它当格号（有条码时仍以条码为准，两者不一致会被标成冲突）。
    if (o.manualCode) fd.append('manual_code', o.manualCode);
    // side_code = 界面选的那一面（如 34B）。后端用它挡"格号不属于这个面"，
    // 这是没条码时唯一的硬约束（前端下拉挡不住手打和脚本）。
    if (o.sideCode) fd.append('side_code', o.sideCode);
    const r = await fetch(BASE + '/scans', { method: 'POST', body: fd });
    let d = null;
    try { d = await r.json(); } catch (e) { d = null; }
    if (!r.ok) return toError(msgOf(d, r.status), 'HTTP_' + r.status);

    const rejected = d.status === 'rejected';
    return {
      capture_id: String(d.scan_id),
      status: rejected ? 'rejected' : 'ok',
      cell_id: d.cell_code || '',
      cell_source: d.cell_code ? 'barcode' : 'none',
      reject_reason: (d.reasons || []).map(x => x.message),
      books_total: 0,
      misplaced: 0,
      suspect: 0,
      overlay_url: '',            // 没有标记图，详情页用原图
      scan_id: d.scan_id,
      can_manual: !!d.can_manual,
    };
  }

  /* 改这一条拍摄的格号 —— 被拒的**救回**、已读完的**改绑**。
   * 后端 `PATCH /scans/{id}/cell` 一直都有（状态机自己分流：rejected → 绑格号重排进队列，
   * 其它 → 改绑），但**整个前端一处都没接**，于是现场"选错面被打回"只能重拍一张
   * （2026-11-09 补）。返回结构和 createCapture 对齐，页面不用分叉。 */
  async function patchScanCell(scanId, cellCode) {
    if (MODE === 'mock') return toError('演示模式不支持改格号', 'NOT_SUPPORTED');
    const code = String(cellCode || '').trim().toUpperCase();
    if (!code) return toError('格号不能为空', 'BAD_CELL');
    const r = await req(`/scans/${scanId}/cell`,
      { method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cell_code: code }) });
    if (r && r.httpError) return r;
    return {
      scan_id: r.scan_id, status: r.status,
      cell_id: r.cell_code || '', cell_path: r.cell_path || '',
      reject_reason: [], can_manual: !!r.can_manual,
    };
  }

  // ══════════════════════════════════════════════════════════
  // 8. 格级备注 —— 没有落点
  //    cells 是"物理位置的描述，几乎不变"，备注是"这一轮为什么没处理"，
  //    属于每轮的事实，塞进 cells 会跨轮串味。要真做，得给它一张表或挂到 scans 上。
  // ══════════════════════════════════════════════════════════
  async function updateCellNote(cellId, note, roundId = null) {
    if (MODE === 'mock') return mockUpdateCellNote(cellId, note, roundId);
    return toError('格位备注暂未开放：还没定它挂在格上还是挂在这一次拍摄上',
                   'NOT_SUPPORTED');
  }

  // ══════════════════════════════════════════════════════════
  // 9. 手动补录 —— 漏读的书
  //    observations 原先只装引擎读到的原文。人补的书还是落在这张表里，
  //    靠 `source` 列区分（`ocr` / `manual`）：不另建表，因为它要参与本数
  //    统计、要能改号、要出现在同一份列表里；分开存反而到处要 union。
  //    `source` 是**删除时的凭据**：`manual`（补错了）和 `ocr`（识别多出来的假书，
  //    2026-11-16 起）都能删；不认识的来源后端一律拒绝。
  // ══════════════════════════════════════════════════════════
  /* 补录一本漏读的书。
   * 落点是 observations 里一条 `source='manual'` 的读数 —— 不是另建一张表：
   * 它要参与本数统计、要能改号、要出现在同一张表里，才能和识别出来的书一样被对待。
   * 后端会顺手记一条 correct，所以状态显示「已改号」（号是人给的，这是事实）。
   * `afterObsId` = 插在这本之后（界面当前选中的那本）；不传就排最后。
   * 漏读的书在架上有真实位置，一律补到末尾会让人核对时顺序整体错位。 */
  async function addBook(scanId, callNo, afterObsId) {
    if (MODE === 'mock') return toError('演示模式不支持补录', 'NOT_SUPPORTED');
    const v = String(callNo || '').trim().toUpperCase();
    if (!v) return toError('索书号不能为空', 'BAD_CALL_NO');
    if (!/^[A-Z]{1,2}\d/.test(v)) {
      return toError('索书号要以类号开头，例如 I247.57/Z318', 'BAD_CALL_NO');
    }
    const r = await req(`/scans/${scanId}/books`,
      { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ call_no: v, operator: '复核',
                               after_obs_id: afterObsId || null }) });
    if (r && r.httpError) return r;
    return { book: r };
  }

  /* 看不清 · 标待核查（2026-11-07）：补一本但号留空。
   * 本数要对（漏读也是一本），号由第二趟现场核查的人补。 */
  async function addBookUnknown(scanId, afterObsId) {
    if (MODE === 'mock') return toError('演示模式不支持补录', 'NOT_SUPPORTED');
    const r = await req(`/scans/${scanId}/books`,
      { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ call_no: '', unknown: true, operator: '复核',
                               after_obs_id: afterObsId || null }) });
    if (r && r.httpError) return r;
    return { book: r };
  }

  /* 删除走 `setBookStatus(bookId,'deleted')`（软删：追加一条 deleted 处置）。
   * 2026-11-16 起不再有"物理删一条读数"这条路 —— 删错了要能撤销，
   * 而撤销的前提是那条记录还在。后端 `DELETE /scans/{id}/books/{obs}` 保留着，
   * 语义也是软删（给脚本 / 老客户端用），界面不走它。 */

  // ══════════════════════════════════════════════════════════
  // mock 分支（保留，后端没起时可以切回来演示）
  // ══════════════════════════════════════════════════════════
  const LS_KEY = 'booksync_mock_db_' +
    ((window.MOCK && window.MOCK.meta && window.MOCK.meta.mock_version) || 'v1');
  let db = null;

  function store() {
    if (db) return db;
    try {
      const raw = localStorage.getItem(LS_KEY);
      if (raw) { db = JSON.parse(raw); return db; }
    } catch (e) { /* 隐私模式，退化为纯内存 */ }
    db = JSON.parse(JSON.stringify(window.MOCK || { rounds: [], cells: [], books: [] }));
    return db;
  }
  function persist() {
    if (!db) return;
    try { localStorage.setItem(LS_KEY, JSON.stringify(db)); } catch (e) { /* 忽略 */ }
  }
  function resetMock() {
    try { localStorage.removeItem(LS_KEY); db = null; } catch (e) { /* 忽略 */ }
  }
  const sleep = ms => new Promise(r => setTimeout(r, ms));

  async function mockRounds() {
    await sleep(20);
    return { rounds: store().rounds };
  }

  async function mockGrid({ round_id, state, q, sort }) {
    await sleep(30);
    const d = store();
    const rid = round_id || (d.rounds[0] && d.rounds[0].round_id);
    const all = d.cells.filter(c => c.round_id === rid);
    const books = d.books.filter(b => b.round_id === rid);
    const stats = {
      cells_total: all.length,
      cells_unshot: all.filter(c => c.state === 'unshot').length,
      cells_processing: all.filter(c => c.state === 'processing').length,
      cells_pending: all.filter(c => c.state === 'pending').length,
      cells_processed: all.filter(c => c.state === 'processed').length,
      cells_error: all.filter(c => c.state === 'error').length,
      books_total: books.length,
      books_processed: books.filter(b => b.status === 'done').length,
    };
    let list = state === 'all' ? all : all.filter(c => c.state === state);
    const kw = (q || '').trim().toUpperCase();
    if (kw) list = list.filter(c => c.cell_id.toUpperCase().includes(kw));
    list = list.slice().sort((a, b) =>
      sort === 'desc' ? (b.row * 100 + b.layer) - (a.row * 100 + a.layer)
                      : (a.row * 100 + a.layer) - (b.row * 100 + b.layer));
    return { round_id: rid, stats, cells: list };
  }

  async function mockCell(cellId, roundId) {
    await sleep(30);
    const d = store();
    const rid = roundId || (d.rounds[0] && d.rounds[0].round_id);
    const cell = d.cells.find(c => c.cell_id === cellId && c.round_id === rid);
    if (!cell) return toError('这一轮还没有该格位的记录', 'NOT_FOUND');
    const books = d.books.filter(b => b.cell_id === cellId && b.round_id === rid)
                          .sort((a, b) => a.seq - b.seq);
    const nDone = books.filter(b => b.status === 'done').length;
    return {
      cell,
      stats: { books_total: books.length, books_done: nDone,
               books_pending: books.length - nDone,
               books_deleted: books.filter(b => b.status === 'deleted').length },
      books,
    };
  }

  async function mockUpdateBook(bookId, patch) {
    await sleep(20);
    const b = store().books.find(x => x.book_id === bookId);
    if (!b) return toError('书不存在', 'NOT_FOUND');
    Object.assign(b, patch);
    persist();
    return { book: b };
  }

  async function mockSetBookStatus(bookId, status, note) {
    await sleep(20);
    const d = store();
    const b = d.books.find(x => x.book_id === bookId);
    if (!b) return toError('书不存在', 'NOT_FOUND');
    b.status = status;
    if (note !== undefined) b.note = note;
    persist();
    return { book: b, cell_state: null };
  }

  async function mockSetCellStatus(cellId, status, roundId) {
    await sleep(20);
    const d = store();
    const rid = roundId || (d.rounds[0] && d.rounds[0].round_id);
    const cell = d.cells.find(c => c.cell_id === cellId && c.round_id === rid);
    if (!cell) return toError('格位不存在', 'NOT_FOUND');
    cell.state = status;
    persist();
    return { cell };
  }

  async function mockCreateCapture() {
    await sleep(600);
    return { capture_id: 'c_mock', status: 'ok', cell_id: '34B-5-2',
             cell_source: 'barcode', reject_reason: [], books_total: 0,
             misplaced: 0, suspect: 0, overlay_url: '' };
  }

  async function mockUpdateCellNote(cellId, note, roundId) {
    await sleep(20);
    const d = store();
    const rid = roundId || (d.rounds[0] && d.rounds[0].round_id);
    const c = d.cells.find(x => x.cell_id === cellId && x.round_id === rid);
    if (!c) return toError('格位不存在', 'NOT_FOUND');
    c.note = note;
    persist();
    return { cell: c };
  }

  async function mockAddBook(cellId, roundId, { call_no, title, status }) {
    await sleep(20);
    const d = store();
    const rid = roundId || (d.rounds[0] && d.rounds[0].round_id);
    const sib = d.books.filter(b => b.cell_id === cellId && b.round_id === rid);
    const seq = sib.length ? Math.max(...sib.map(b => b.seq)) + 1 : 1;
    const book = { round_id: rid, book_id: 'b_m' + Date.now(), cell_id: cellId,
                   seq, call_no, title, status, note: '', verdict: 'ok',
                   confidence: 1, ocr_call_no: '', source: 'manual', crop_url: null };
    d.books.push(book);
    persist();
    return { book };
  }

  async function getFieldChecks({roundId, side, page=1, includeResolved=false}={}) {
    const q = new URLSearchParams({page, include_resolved:includeResolved});
    if (roundId) q.set('round_id', roundId);
    if (side) q.set('side', side);
    const d = await req('/field-checks?' + q);
    if (d.httpError) return d;
    return {roundId:d.round_id, total:d.total, pending:d.pending, page:d.page,
      pageSize:d.page_size, items:d.items.map(x => ({obsId:x.obs_id, scanId:x.scan_id,
        cellCode:x.cell_code, sideCode:x.side_code, volume:x.volume_raw, title:x.title_raw,
        callNo:x.corrected_call_no || [x.cls_raw,x.cutter_raw].filter(Boolean).join('/'),
        actionType:x.action_type, actionId:x.action_id}))};
  }
  async function fieldAction(item, type, callNo) {
    return req(`/scans/${item.scanId}/observations/${item.obsId}/actions`, {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({type, corrected_call_no:callNo || null, operator:'现场核查'})});
  }
  async function undoFieldAction(item) {
    return req(`/scans/${item.scanId}/actions/${item.actionId}/revoke`, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({operator:'现场核查'})});
  }

  return {
    getFieldChecks, fieldAction, undoFieldAction,
    getRounds, openRound, closeRound, deleteRound,
    getGrid, getCell, getScan, getCellActions, getSides, getSideDetail,
    updateBook, setBookStatus, setCellStatus, markUnreadable, markEmpty, createCapture,
    patchScanCell,
    updateCellNote, addBook, addBookUnknown, resetMock,
    currentSide, setSide,
  };
})();
