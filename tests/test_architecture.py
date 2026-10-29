# -*- coding: utf-8 -*-
"""分层静态检查 —— 把 `docs/refactor/04-架构设计.md` 第三节的规则变成红灯。

为什么必须有这一份：Python 没有 Maven 的模块隔离，`domain` 想 import
`infrastructure` 谁也拦不住。没有这个测试，架构文档就只是一句口号。

做法：用 `ast` 解析所有 .py 的 import，**不 import 任何模块**（毫秒级，
不需要 GPU、不需要数据库、不需要 paddleocr）。

规则（与 04 文档第三节的表逐字对应）：

    domain          只许 domain / types，**不许任何第三方库**
    infrastructure  只许 domain / types / infrastructure + 第三方
    api             只许 api / types / domain.*.model（不许 service / adapter）
    trigger         只许 trigger / api / domain / types
    app             全部
    types           只许标准库

domain 内部还有方向：model → model；adapter → model；service → model + adapter。
"""
import ast
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "booksync" / "core"

LAYERS = ("api", "trigger", "domain", "infrastructure", "types", "app")

ALLOWED: Dict[str, set] = {
    "types": {"types"},
    "domain": {"domain", "types"},
    "infrastructure": {"domain", "types", "infrastructure"},
    "api": {"api", "types", "domain"},
    "trigger": {"trigger", "api", "domain", "types"},
    "app": set(LAYERS),
}

THIRD_PARTY_OK = {"infrastructure", "app", "api", "trigger"}
"""这四层可以用第三方库（paddle / sqlite3 / fastapi / pydantic）。

`api` 允许 pydantic 是架构的既定选择：对外契约本来就用它描述，
它是"数据形状"的一部分，不是业务判断。domain 一个都不许。
"""

STDLIB = set(sys.stdlib_module_names) | {"__future__", "typing_extensions"}


def _files() -> List[Path]:
    return sorted(p for p in CORE.rglob("*.py") if "__pycache__" not in p.parts)


def _layer_of(path: Path) -> str:
    rel = path.relative_to(CORE)
    return rel.parts[0] if len(rel.parts) > 1 else ""


def _mod_parts(path: Path) -> List[str]:
    """这个文件所在的包（不含文件名）。__init__.py 是包本身。"""
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    return parts[:-1]


def imports_of(path: Path) -> List[Tuple[str, int]]:
    """返回 [(绝对模块名, 行号)]。相对 import 解析成绝对名。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    pkg = _mod_parts(path)
    out: List[Tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.append((a.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                # level=1 → 当前包；level=2 → 上一级
                base = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                name = ".".join(base + (node.module.split(".") if node.module else []))
                out.append((name, node.lineno))
            elif node.module:
                out.append((node.module, node.lineno))
    return out


def _layer_of_module(name: str) -> Tuple[str, List[str]]:
    """'booksync.core.domain.x' → ('domain', ['domain','x'])。外部模块返回 ('', [])。"""
    parts = name.split(".")
    if len(parts) < 3 or parts[0] != "booksync" or parts[1] != "core":
        return "", []
    return parts[2], parts[2:]


def _violations() -> List[str]:
    bad: List[str] = []
    for f in _files():
        layer = _layer_of(f)
        if layer not in LAYERS:
            continue
        for name, lineno in imports_of(f):
            loc = f"{f.relative_to(ROOT)}:{lineno}"
            target, rest = _layer_of_module(name)
            if not target:
                # 外部模块：domain / types 不许用第三方（stdlib 除外）
                top = name.split(".")[0]
                if top in ("booksync", "") or top in STDLIB:
                    continue
                if layer not in THIRD_PARTY_OK:
                    bad.append(f"{loc}  →  {layer} 不许 import 第三方库 `{name}`")
                continue
            if target not in ALLOWED[layer]:
                bad.append(f"{loc}  →  {layer} 不许 import {target}（`{name}`）")
                continue
            if layer == "api" and target == "domain":
                if len(rest) < 3 or rest[2] != "model":
                    bad.append(
                        f"{loc}  →  api 只许 import domain.*.model，不许 `{name}`"
                        "（service / adapter 是内部实现，露出去就等于把业务规则写进契约）")
    return bad


def test_layering():
    bad = _violations()
    assert not bad, "分层被破坏：\n" + "\n".join(bad)


# ── domain 内部方向 ────────────────────────────────────────────

DOMAIN_INNER = {
    "model": {"model"},
    "adapter": {"model"},
    "service": {"model", "adapter", "service"},
}


def test_domain_inner_direction():
    """model 不许 import service（那是循环依赖，运行期 ImportError）。"""
    bad = []
    for f in (CORE / "domain").rglob("*.py"):
        rel = f.relative_to(CORE / "domain").parts
        # domain/<域>/model|x/adapter|service/...
        inner = next((p for p in rel if p in DOMAIN_INNER), None)
        if inner is None:
            continue
        for name, lineno in imports_of(f):
            target, rest = _layer_of_module(name)
            if target != "domain":
                continue
            # rest = ['domain', <域>, <内层>, ...]
            sub = rest[2] if len(rest) > 2 else ""
            if sub and sub in DOMAIN_INNER and sub not in DOMAIN_INNER[inner]:
                bad.append(f"{f.relative_to(ROOT)}:{lineno}  →  {inner} 不许 import {sub}")
    assert not bad, "domain 内部方向错了：\n" + "\n".join(bad)


# ── 反向保障：这个测试本身得能抓到违规 ─────────────────────────

def test_detector_catches_violation(tmp_path=None):
    """拿一行真违规喂给检测逻辑，确认它会红 —— 否则测试可能永远绿。"""
    fake = ROOT / "booksync" / "core" / "domain" / "_probe_bad.py"
    try:
        fake.write_text(
            "from booksync.core.infrastructure.storage.repo import SqliteScanRepository\n",
            encoding="utf-8")
        assert any("_probe_bad" in v for v in _violations())
    finally:
        fake.unlink(missing_ok=True)


if __name__ == "__main__":
    # 没有 pytest 的机器（比如只有 GPU 环境）直接 `python tests/test_architecture.py`
    test_layering()
    test_domain_inner_direction()
    test_detector_catches_violation()
    print(f"OK · {len(_files())} 个文件的分层与 import 方向都合规")
