from __future__ import annotations

import json
import re
from typing import Any

NUM = r"-?\d+(?:\.\d+)?"
PICK_RE = re.compile(rf"^PICK\(([LR]),\s*([A-Za-z0-9_]+),\s*(\d+)\)$")
HO_R_RE = re.compile(r"^HANDOFF_TO_R\(\s*L\s*,\s*R\s*\)$")
HO_L_RE = re.compile(r"^HANDOFF_TO_L\(\s*R\s*,\s*L\s*\)$")
PLACE_IN_RE = re.compile(r"^PLACE_IN\(([LR]),\s*([A-Za-z0-9_]+)\)$")
PLACE_AT_RE = re.compile(rf"^PLACE_AT\(([LR]),\s*([A-Za-z0-9_]+),\s*(ABS\(\s*({NUM})\s*,\s*({NUM})\s*\)|OFFSET_FROM\(\s*([A-Za-z0-9_]+)\s*,\s*({NUM})\s*,\s*({NUM})\s*\))\)$")


def normalize_dsl_text(text: str) -> str:
    s = (text or "").strip()
    s = re.sub(r"```(?:\w+)?|```", "", s).strip()
    s = re.sub(rf"[\s;；]+(?=(?:PICK|PLACE_IN|PLACE_AT|HANDOFF_TO_R|HANDOFF_TO_L)\s*\()", "\n", s)
    s = re.sub(r"\s*,\s*", ", ", s)
    return "\n".join(ln.strip() for ln in s.splitlines() if ln.strip())


def split_blocks(dsl: str) -> list[list[str]]:
    text = normalize_dsl_text(dsl)
    if not text:
        return []
    blocks = re.split(r"\n(?=PICK\()", text)
    return [[ln.strip() for ln in b.splitlines() if ln.strip()] for b in blocks if b.strip()]


def parse_dsl(dsl: str) -> dict[str, Any]:
    blocks_raw = split_blocks(dsl)
    errors: list[str] = []
    chain_errors: list[str] = []
    blocks: list[dict[str, Any]] = []
    holder_chain_ok = True
    default_arm_placeholder = True
    envelope_ok = True

    for bi, lines in enumerate(blocks_raw):
        m = PICK_RE.match(lines[0]) if lines else None
        if not m:
            errors.append(f"块 {bi+1} 首行不是合法 PICK(臂,物体,g)")
            holder_chain_ok = False
            continue
        pick_arm, obj, g = m.group(1), m.group(2), int(m.group(3))
        handoff: str | None = None
        places: list[dict[str, Any]] = []
        for ln in lines[1:]:
            if HO_R_RE.match(ln) or HO_L_RE.match(ln):
                if handoff is not None:
                    errors.append(f"块 {bi+1} 存在多个交接")
                    holder_chain_ok = False
                handoff = "L2R" if ln.startswith("HANDOFF_TO_R") else "R2L"
            else:
                mp_in = PLACE_IN_RE.match(ln)
                mp_at = PLACE_AT_RE.match(ln)
                if mp_in:
                    places.append({"kind": "IN", "arm": mp_in.group(1), "target": mp_in.group(2)})
                elif mp_at:
                    arm, pobj = mp_at.group(1), mp_at.group(2)
                    if mp_at.group(6) is not None:
                        dx, dy = float(mp_at.group(7)), float(mp_at.group(8))
                        if abs(dx) > 22.0001 or abs(dy) > 22.0001:
                            envelope_ok = False
                        places.append({"kind": "OFFSET_FROM", "arm": arm, "target": pobj, "ref": mp_at.group(6), "dx": dx, "dy": dy})
                    else:
                        x, y = float(mp_at.group(4)), float(mp_at.group(5))
                        if abs(x) > 42.0001 or abs(y) > 32.0001:
                            envelope_ok = False
                        places.append({"kind": "ABS", "arm": arm, "target": pobj, "x": x, "y": y})
                else:
                    errors.append(f"非法语句: {ln}")
                    holder_chain_ok = False
        if len(places) != 1:
            errors.append(f"块 {bi+1} 应恰有 1 条 PLACE 语句，实得 {len(places)}")
            holder_chain_ok = False
        expected_pick = ("L" if handoff == "L2R" else "R") if handoff else None
        if handoff == "L2R" and pick_arm != "L":
            holder_chain_ok = False
            chain_errors.append(f"块 {bi+1} HANDOFF_TO_R 前应由 L 臂抓取")
        if handoff == "R2L" and pick_arm != "R":
            holder_chain_ok = False
            chain_errors.append(f"块 {bi+1} HANDOFF_TO_L 前应由 R 臂抓取")
        if places and handoff:
            place_arm = places[0]["arm"]
            need_place = "R" if handoff == "L2R" else "L"
            if place_arm != need_place:
                holder_chain_ok = False
                chain_errors.append(f"块 {bi+1} 交接后放置臂应为 {need_place}，实为 {place_arm}")
        blocks.append({"pick_arm": pick_arm, "obj": obj, "g": g, "handoff": handoff, "places": places, "expected_pick": expected_pick})

    syntax_ok = len(errors) == 0 and len(blocks) > 0
    return dict(syntax_ok=syntax_ok, errors=errors, chain_errors=chain_errors, blocks=blocks,
                invariants=dict(holder_chain_ok=holder_chain_ok, envelope_ok=envelope_ok))


def scene_x_of(user: str, obj: str) -> float | None:
    m = re.search(re.escape(obj) + r":\s*pos=\(\s*([-+]?\d+(?:\.\d+)?)\s*,", user or "")
    return float(m.group(1)) if m else None


def apply_rule_contract(candidate_dsl: str, user: str) -> str:
    fixed_blocks = []
    for b in split_blocks(candidate_dsl):
        m = PICK_RE.match(b[0]) if b else None
        if not m:
            fixed_blocks.append("\n".join(b))
            continue
        _, obj, g = m.group(1), m.group(2), m.group(3)
        has_hr = any(x.startswith("HANDOFF_TO_R(") for x in b[1:])
        has_hl = any(x.startswith("HANDOFF_TO_L(") for x in b[1:])
        new_lines = []
        pick_arm = m.group(1)
        place_arm = pick_arm
        if has_hr:
            pick_arm, place_arm = "L", "R"
            new_lines.append(f"PICK(L, {obj}, {g})")
            new_lines.append("HANDOFF_TO_R(L, R)")
        elif has_hl:
            pick_arm, place_arm = "R", "L"
            new_lines.append(f"PICK(R, {obj}, {g})")
            new_lines.append("HANDOFF_TO_L(R, L)")
        else:
            ox = scene_x_of(user, obj)
            pick_arm = ("L" if ox < 0 else "R") if ox is not None else pick_arm
            place_arm = pick_arm
            new_lines.append(f"PICK({pick_arm}, {obj}, {g})")

        for ln in b[1:]:
            if ln.startswith("HANDOFF"):
                continue
            if ln.startswith("PLACE_IN("):
                new_lines.append(re.sub(r"^PLACE_IN\([LR],", f"PLACE_IN({place_arm},", ln))
            elif ln.startswith("PLACE_AT("):
                pl = re.sub(r"^PLACE_AT\([LR],", f"PLACE_AT({place_arm},", ln)
                matches = list(re.finditer(rf"-?{NUM[2:]}" if False else r"-?\d+\.\d+|-?\d+", pl))
                if "OFFSET_FROM" in pl and len(matches) >= 2:
                    m1, m2 = matches[-2], matches[-1]
                    dx = max(-22.0, min(22.0, float(m1.group(0))))
                    dy = max(-22.0, min(22.0, float(m2.group(0))))
                    pl = pl[:m1.start()] + f"{dx:.1f}" + pl[m1.end():m2.start()] + f"{dy:.1f}" + pl[m2.end():]
                elif "ABS" in pl and len(matches) >= 2:
                    m1, m2 = matches[-2], matches[-1]
                    x = max(-42.0, min(42.0, float(m1.group(0))))
                    y = max(-32.0, min(32.0, float(m2.group(0))))
                    fmt = lambda v: str(int(round(v))) if abs(v - round(v)) < 1e-6 else f"{v:.1f}"
                    pl = pl[:m1.start()] + fmt(x) + pl[m1.end():m2.start()] + fmt(y) + pl[m2.end():]
                new_lines.append(pl)
        fixed_blocks.append("\n".join(new_lines))
    return "\n".join(fixed_blocks)


def _canon_for_compare(dsl: str) -> list[dict[str, Any]] | None:
    p = parse_dsl(dsl)
    if not p["syntax_ok"]:
        return None
    return p["blocks"]


def semantic_match_tol(pred_dsl: str, gt_dsl: str, tol: float = 0.5) -> dict[str, Any]:
    nb, gb = _canon_for_compare(pred_dsl), _canon_for_compare(gt_dsl)
    if nb is None or gb is None:
        return dict(syntax_ok=nb is not None, semantic_ok=False, reason="语法解析失败")
    if len(nb) != len(gb):
        return dict(syntax_ok=True, semantic_ok=False, reason=f"动作块数不同 ({len(nb)} vs {len(gb)})")
    diffs = []
    for i, (b, g) in enumerate(zip(nb, gb)):
        if b["handoff"] != g["handoff"]:
            diffs.append(f"块{i+1} 交接方向不一致")
        if b["pick_arm"] != g["pick_arm"]:
            diffs.append(f"块{i+1} 抓取臂不一致 ({b['pick_arm']} vs {g['pick_arm']})")
        if b["obj"] != g["obj"] or b["g"] != g["g"]:
            diffs.append(f"块{i+1} 目标物体/抓取索引不一致")
        bp, gp = b["places"][0], g["places"][0]
        if bp["kind"] != gp["kind"] or bp["arm"] != gp["arm"]:
            diffs.append(f"块{i+1} 放置类型/臂不一致")
        elif bp["kind"] == "ABS":
            if abs(bp["x"] - gp["x"]) > tol or abs(bp["y"] - gp["y"]) > tol:
                diffs.append(f"块{i+1} ABS 坐标误差超过 {tol}cm")
        elif bp["kind"] == "OFFSET_FROM":
            if bp["ref"] != gp["ref"] or abs(bp["dx"] - gp["dx"]) > tol or abs(bp["dy"] - gp["dy"]) > tol:
                diffs.append(f"块{i+1} 相对偏移不一致")
    return dict(syntax_ok=True, semantic_ok=(len(diffs) == 0), reason="通过" if not diffs else "；".join(diffs))


SCENARIOS: list[dict[str, Any]] = [
    dict(
        id="handoff_l2r", title="左到右交接（故意放错手臂）",
        user="Scene on table (origin center, +x right, +y away from robot):\n  blue_block: pos=(-12.4, 3.0) cm\n  yellow_block: pos=(18.2, 5.1) cm\nContainers (cm): yellow_basket=(7.1,1.0), white_basket=(-32.0,28.0)\nInstruction: 请用左臂把 blue block 递给右臂，再放到 (4, 6) 处。",
        instruction="请用左臂把 blue block 递给右臂，再放到 (4, 6) 处。",
        candidate_dsl="PICK(R, blue_block, 0)\nHANDOFF_TO_R(L, R)\nPLACE_AT(L, blue_block, ABS(4, 6))",
        gt="PICK(L, blue_block, 0)\nHANDOFF_TO_R(L, R)\nPLACE_AT(R, blue_block, ABS(4, 6))",
    ),
    dict(
        id="default_arm_left", title="左侧物体非交接放置（模型误用右臂）",
        user="Scene on table (origin center, +x right, +y away from robot):\n  bread: pos=(-19.0, -2.5) cm\n  orange_block: pos=(15.0, 2.0) cm\nContainers (cm): white_basket=(7.1,1.0), yellow_basket=(-32.0,28.0)\nInstruction: 帮我把 bread 丢进 yellow basket。",
        instruction="帮我把 bread 丢进 yellow basket。",
        candidate_dsl="PICK(R, bread, 0)\nPLACE_IN(R, yellow_basket)",
        gt="PICK(L, bread, 0)\nPLACE_IN(L, yellow_basket)",
    ),
    dict(
        id="envelope_clamp", title="超出物理桌面包络的偏移数值",
        user="Scene on table (origin center, +x right, +y away from robot):\n  red_block: pos=(12.0, 2.0) cm\nContainers (cm): white_box=(7.1,1.0)\nInstruction: 将 red_block 相对 white_box 向左偏移 35 cm。",
        instruction="将 red_block 相对 white_box 向左偏移 35 cm。",
        candidate_dsl="PICK(R, red_block, 0)\nPLACE_AT(R, red_block, OFFSET_FROM(white_box, -35.0, 0))",
        gt="PICK(R, red_block, 0)\nPLACE_AT(R, red_block, OFFSET_FROM(white_box, -22.0, 0))",
    ),
    dict(
        id="already_right", title="原本正确的计划（验证契约零损伤）",
        user="Scene on table (origin center, +x right, +y away from robot):\n  yellow_block: pos=(19.0, 7.0) cm\nContainers (cm): white_bag=(34.0,26.0)\nInstruction: 请把 yellow block 放进 white bag。",
        instruction="请把 yellow block 放进 white bag。",
        candidate_dsl="PICK(R, yellow_block, 0)\nPLACE_IN(R, white_bag)",
        gt="PICK(R, yellow_block, 0)\nPLACE_IN(R, white_bag)",
    ),
]
