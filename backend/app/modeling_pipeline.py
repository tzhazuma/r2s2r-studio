# -*- coding: utf-8 -*-
"""Real2Sim automatic modeling pipeline.

Turns uploaded images/videos (or a natural-language description) into a
validated MuJoCo MJCF scene built on the dual-PiPER lab template, renders
perspective/top previews, writes a USD (usda) approximation, and packages a
self-contained zip.

Vision path:
* If an ArUco marker (DICT_6X6_250) is present, a planar homography is solved
  from the marker corners using ``square_mm`` as the physical marker size
  (plus an approximate solvePnP extrinsic estimate recorded in calibration.json).
* Otherwise the pipeline falls back to a table-plane approximation (image
  centre = table origin, default 0.70 m x 0.45 m field of view) — stats
  ``calibrated`` is reported honestly as false in this case.
Colour blobs are segmented in HSV with morphological filtering and connected
components; a low-saturation bright rectangle is treated as the container.
Detections from up to 16 frames are fused with 0.04 m clustering + median.
"""
from __future__ import annotations

import base64
import copy
import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from .model_config import DEFAULT_MODELING_CONFIG, MODELING_ENGINES, clean_modeling_cfg

import cv2
import mujoco
import numpy as np
import xml.etree.ElementTree as ET

APP_DIR = Path(__file__).resolve().parent
TWIN_ASSETS_DIR = APP_DIR / "data" / "twin_assets"
TEMPLATE_XML = TWIN_ASSETS_DIR / "scene.xml"
MESHES_DIR = TWIN_ASSETS_DIR / "meshes"

DEFAULT_TABLE_SIZE = [0.9, 0.7]
IMAGE_FOV_WIDTH_M = 0.70
IMAGE_FOV_HEIGHT_M = 0.45

DEFAULT_BLOCKS: list[dict[str, Any]] = [
    {
        "name": "yellow_block", "label": "黄积木", "color": "yellow",
        "pos": [-0.2066, 0.0152, 0.0257], "size": [0.0466, 0.0560, 0.0514],
        "rgba": [0.92, 0.72, 0.10, 1.0],
    },
    {
        "name": "orange_block", "label": "橙积木", "color": "orange",
        "pos": [0.3157, -0.0111, 0.0275], "size": [0.0596, 0.0572, 0.0550],
        "rgba": [0.92, 0.38, 0.08, 1.0],
    },
]
DEFAULT_BASKET: dict[str, Any] = {
    "name": "white_basket", "label": "白色篮子",
    "pos": [0.0708, 0.0104, 0.0], "size": [0.3304, 0.3896, 0.10],
    "rgba": [0.90, 0.90, 0.90, 1.0],
}
BLOCK_DEFAULT_SIZE = [0.0466, 0.0560, 0.0514]
BOX_DEFAULT_SIZE = [0.060, 0.060, 0.060]

COLOR_DEFS: list[dict[str, Any]] = [
    dict(key="yellow", zh="黄", en="yellow", body="yellow_block", rgba=[0.92, 0.72, 0.10, 1.0],
         ranges=[(18, 35)], s_min=80, v_min=70),
    dict(key="orange", zh="橙", en="orange", body="orange_block", rgba=[0.92, 0.38, 0.08, 1.0],
         ranges=[(6, 18)], s_min=150, v_min=70),
    dict(key="red", zh="红", en="red", body="red_block", rgba=[0.86, 0.15, 0.12, 1.0],
         ranges=[(0, 6), (170, 179)], s_min=100, v_min=60),
    dict(key="green", zh="绿", en="green", body="green_block", rgba=[0.16, 0.68, 0.26, 1.0],
         ranges=[(42, 70)], s_min=90, v_min=80),
    dict(key="blue", zh="蓝", en="blue", body="blue_block", rgba=[0.12, 0.35, 0.86, 1.0],
         ranges=[(90, 130)], s_min=80, v_min=50),
    dict(key="purple", zh="紫", en="purple", body="purple_block", rgba=[0.55, 0.25, 0.75, 1.0],
         ranges=[(131, 160)], s_min=60, v_min=45),
]
COLOR_BY_KEY = {c["key"]: c for c in COLOR_DEFS}

VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".mpg", ".mpeg"}
NAME_RE = re.compile(r"[^A-Za-z0-9_]")


# ------------------------------------------------------------------ helpers
def _sanitize_name(name: str | None, fallback: str = "object") -> str:
    s = NAME_RE.sub("_", str(name or "").strip())
    if not s or not re.match(r"[A-Za-z_]", s[0]):
        s = fallback + ("_" + s if s else "")
    return s[:40]


def _ensure_unique(name: str, used: set[str]) -> str:
    if name not in used:
        used.add(name)
        return name
    i = 2
    while f"{name}_{i}" in used:
        i += 1
    out = f"{name}_{i}"
    used.add(out)
    return out


def _read_image(path: Path) -> np.ndarray | None:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


def _imread_bytes(data: bytes) -> np.ndarray | None:
    try:
        arr = np.frombuffer(data, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _encode_jpeg(img_bgr: np.ndarray, quality: int = 82) -> bytes:
    ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        return b""
    return buf.tobytes()


def _norm_color_rgba(color_key: str) -> list[float]:
    c = COLOR_BY_KEY.get(color_key)
    return list(c["rgba"]) if c else [0.5, 0.5, 0.5, 1.0]


def _zh_color(color_key: str) -> str:
    c = COLOR_BY_KEY.get(color_key)
    return c["zh"] if c else color_key


# ------------------------------------------------------------ scene building
def _find_body(worldbody: ET.Element, name: str) -> ET.Element | None:
    for child in list(worldbody):
        if child.tag == "body" and child.get("name") == name:
            return child
    return None


def _format_vec(vals: list[float] | tuple[float, ...]) -> str:
    return " ".join(f"{float(v):.5f}" for v in vals)


def _box_inertia(mass: float, half: list[float]) -> list[float]:
    hx, hy, hz = half
    return [
        mass / 3.0 * (hy * hy + hz * hz),
        mass / 3.0 * (hx * hx + hz * hz),
        mass / 3.0 * (hx * hx + hy * hy),
    ]


def build_scene_xml(objects: list[dict[str, Any]]) -> str:
    """Build a complete MJCF string from the dual-PiPER template + layout."""
    tree = ET.parse(str(TEMPLATE_XML))
    root = tree.getroot()
    compiler = root.find("compiler")
    if compiler is not None:
        compiler.set("meshdir", "meshes")
    worldbody = root.find("worldbody")
    if worldbody is None:
        raise ValueError("模板场景缺少 worldbody")

    base_block = _find_body(worldbody, "yellow_block")
    template_basket = _find_body(worldbody, "white_basket")
    if base_block is None:
        raise ValueError("模板场景缺少 yellow_block")

    blocks = [o for o in objects if o.get("role") != "container" and o.get("name") != "white_basket"]
    container = next((o for o in objects if o.get("role") == "container" or o.get("name") == "white_basket"), None)

    # build block bodies
    new_blocks: list[ET.Element] = []
    used_names: set[str] = set()
    for obj in blocks:
        name = _ensure_unique(_sanitize_name(obj.get("name"), "block"), used_names)
        body = copy.deepcopy(base_block)
        body.set("name", name)
        body.set("quat", "1 0 0 0")
        size = obj.get("size") or BLOCK_DEFAULT_SIZE
        try:
            size = [max(0.01, float(size[0])), max(0.01, float(size[1])), max(0.01, float(size[2]))]
        except Exception:
            size = list(BLOCK_DEFAULT_SIZE)
        half = [s / 2.0 for s in size]
        pos = obj.get("pos") or [0.0, 0.0, half[2]]
        try:
            pos = [float(pos[0]), float(pos[1]), float(pos[2])]
        except Exception:
            pos = [0.0, 0.0, half[2]]
        pos[2] = max(float(pos[2]), float(half[2]))
        body.set("pos", _format_vec(pos))
        rgba = obj.get("rgba") or [0.92, 0.72, 0.10, 1.0]
        try:
            rgba = [float(x) for x in rgba][:4]
            while len(rgba) < 4:
                rgba.append(1.0)
        except Exception:
            rgba = [0.92, 0.72, 0.10, 1.0]
        mass = float(obj.get("mass") or min(0.5, max(0.02, 0.06 * (half[0] * half[1] * half[2]) / (0.0233 * 0.028 * 0.0257))))
        inertial = body.find("inertial")
        if inertial is not None:
            inertial.set("pos", "0 0 0")
            inertial.set("quat", "1 0 0 0")
            inertial.set("mass", f"{mass:.5f}")
            ix, iy, iz = _box_inertia(mass, half)
            inertial.set("diaginertia", " ".join(f"{max(v, 1e-6):.8e}" for v in (ix, iy, iz)))
        geoms = body.findall("geom")
        for g in geoms:
            g.set("name", f"{name}_g")
            if obj.get("shape") == "cylinder":
                rad = max(0.01, min(half[0], half[1]))
                g.set("type", "cylinder")
                g.set("size", _format_vec([rad, half[2]]))
            else:
                g.set("type", "box")
                g.set("size", _format_vec(half))
            g.set("pos", "0 0 0")
            g.set("rgba", _format_vec(rgba))
            g.set("friction", "1.5 0.05 0.01")
            g.set("mass", f"{mass:.5f}")
        new_blocks.append(body)

    # build container body
    new_basket: ET.Element | None = None
    if template_basket is not None:
        new_basket = copy.deepcopy(template_basket)
        cpos = (container or {}).get("pos") or [DEFAULT_BASKET["pos"][0], DEFAULT_BASKET["pos"][1], 0.0]
        cx, cy = float(cpos[0]), float(cpos[1])
        new_basket.set("pos", _format_vec([cx, cy, 0.0]))
        new_basket.set("quat", "1 0 0 0")
        csize = (container or {}).get("size") or DEFAULT_BASKET["size"]
        try:
            full_x = min(0.40, max(0.18, float(csize[0])))
            full_y = min(0.44, max(0.18, float(csize[1])))
        except Exception:
            full_x, full_y = DEFAULT_BASKET["size"][0], DEFAULT_BASKET["size"][1]
        half_x = full_x / 2.0
        half_y = full_y / 2.0
        wall_t = 0.0025
        wall_h = 0.05
        rgba = (container or {}).get("rgba") or DEFAULT_BASKET["rgba"]
        geom_specs = {
            "white_basket_bottom": ([half_x, half_y, wall_t], [0.0, 0.0, wall_t]),
            "white_basket_wx1": ([wall_t, half_y, wall_h], [-half_x + wall_t, 0.0, wall_h]),
            "white_basket_wx2": ([wall_t, half_y, wall_h], [half_x - wall_t, 0.0, wall_h]),
            "white_basket_wy1": ([half_x - wall_t, wall_t, wall_h], [0.0, -half_y + wall_t, wall_h]),
            "white_basket_wy2": ([half_x - wall_t, wall_t, wall_h], [0.0, half_y - wall_t, wall_h]),
        }
        for g in new_basket.findall("geom"):
            gname = g.get("name") or ""
            key = gname if gname in geom_specs else None
            if key is None:
                continue
            gsize, gpos = geom_specs[key]
            g.set("size", _format_vec(gsize))
            g.set("pos", _format_vec(gpos))
            g.set("rgba", _format_vec(rgba))
        inertial = new_basket.find("inertial")
        if inertial is not None:
            mass = 0.35
            inertial.set("pos", _format_vec([0.0, 0.0, wall_h]))
            inertial.set("quat", "1 0 0 0")
            inertial.set("mass", f"{mass:.4f}")
            inertial.set("diaginertia", _format_vec(_box_inertia(mass, [half_x, half_y, wall_h])))
        # keep basket body name canonical
        new_basket.set("name", "white_basket")
        if used_names is not None:
            used_names.add("white_basket")

    # rebuild worldbody children in original order, swapping block/basket bodies
    original_children = list(worldbody)
    for child in original_children:
        worldbody.remove(child)
    inserted_blocks = False
    inserted_basket = False
    for child in original_children:
        cname = child.get("name") if child.tag == "body" else None
        if child.tag == "body" and cname == "yellow_block":
            for b in new_blocks:
                worldbody.append(b)
            inserted_blocks = True
            continue
        if child.tag == "body" and cname == "orange_block":
            continue
        if child.tag == "body" and cname == "white_basket":
            if new_basket is not None:
                worldbody.append(new_basket)
                inserted_basket = True
            continue
        worldbody.append(child)
    if not inserted_blocks:
        for b in new_blocks:
            worldbody.insert(0, b)
    if not inserted_basket and new_basket is not None:
        worldbody.append(new_basket)

    ET.indent(root, space="  ")
    xml_text = '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode")
    return xml_text


def referenced_meshes(xml_text: str) -> list[str]:
    """Return mesh file names referenced by <mesh ... file="..."/> in the XML."""
    found = re.findall(r'file="([^"]+\.STL)"', xml_text or "", flags=re.IGNORECASE)
    seen: list[str] = []
    for f in found:
        name = Path(f).name
        if name not in seen:
            seen.append(name)
    return seen


def build_usda(objects: list[dict[str, Any]], bases: dict[str, Any] | None = None) -> str:
    """Write an approximate ASCII USD stage describing the layout (meters, Z-up)."""
    bases = bases or {"baseL": [-0.5, 0.0, 0.0], "baseR": [0.6, 0.0, 0.0]}
    lines: list[str] = [
        "#usda 1.0",
        "(",
        '    defaultPrim = "World"',
        "    doc = \"R2S2R Studio Real2Sim scene (MuJoCo MJCF layout approximated as USD cubes)\"",
        "    metersPerUnit = 1",
        '    upAxis = "Z"',
        ")",
        "",
        'def Xform "World"',
        "{",
        '    def Xform "Table"',
        "    {",
        "        # desktop slab approximation of the MuJoCo ground plane",
        "        def Cube \"table_top\"",
        "        {",
        "            double size = 1",
        "            float3 xformOp:scale = (0.9, 0.7, 0.02)",
        "            double3 xformOp:translate = (0, 0, -0.01)",
        "            float3[] primvars:displayColor = [(0.114, 0.392, 0.376)]",
        '            uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
        "        }",
        "    }",
    ]
    for base_name, base_pos in bases.items():
        bpos = list(base_pos) + [0.0, 0.0] if len(base_pos) < 3 else list(base_pos)
        base_name_s = _sanitize_name(base_name, "base")
        lines += [
            f'    def Xform "{base_name_s}"',
            "    {",
            f"        # {base_name} robot base (approximate 0.12 m cube marker)",
            f'        def Cube "{base_name_s}_base_marker"',
            "        {",
            "            double size = 1",
            "            float3 xformOp:scale = (0.12, 0.12, 0.12)",
            f"            double3 xformOp:translate = ({float(bpos[0]):.4f}, {float(bpos[1]):.4f}, 0.06)",
            "            float3[] primvars:displayColor = [(0.20, 0.20, 0.21)]",
            '            uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
            "        }",
            "    }",
        ]
    used: set[str] = set()
    for obj in objects:
        name = _ensure_unique(_sanitize_name(obj.get("name"), "object"), used)
        pos = obj.get("pos") or [0, 0, 0]
        size = obj.get("size") or BLOCK_DEFAULT_SIZE
        rgba = obj.get("rgba") or [0.5, 0.5, 0.5, 1.0]
        try:
            px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
            sx, sy, sz = float(size[0]), float(size[1]), float(size[2])
            r, g, b = float(rgba[0]), float(rgba[1]), float(rgba[2])
        except Exception:
            continue
        if obj.get("role") == "container":
            # container is a hollow basket in MJCF -> approximate as 5 cubes (bottom + 4 walls)
            hx, hy = sx / 2.0, sy / 2.0
            wall_t, wall_h = 0.005, 0.10
            parts = [
                ("bottom", [sx, sy, 0.02], [px, py, pz + 0.02]),
                ("wall_x1", [wall_t * 2, sy, wall_h], [px - hx + wall_t, py, pz + wall_h / 2]),
                ("wall_x2", [wall_t * 2, sy, wall_h], [px + hx - wall_t, py, pz + wall_h / 2]),
                ("wall_y1", [sx, wall_t * 2, wall_h], [px, py - hy + wall_t, pz + wall_h / 2]),
                ("wall_y2", [sx, wall_t * 2, wall_h], [px, py + hy - wall_t, pz + wall_h / 2]),
            ]
            lines += [f'    def Xform "{name}"', "    {"]
            for suffix, psize, ppos in parts:
                lines += [
                    f'        def Cube "{name}_{suffix}"',
                    "        {",
                    "            double size = 1",
                    f"            float3 xformOp:scale = ({psize[0]:.4f}, {psize[1]:.4f}, {psize[2]:.4f})",
                    f"            double3 xformOp:translate = ({ppos[0]:.4f}, {ppos[1]:.4f}, {ppos[2]:.4f})",
                    f"            float3[] primvars:displayColor = [({r:.3f}, {g:.3f}, {b:.3f})]",
                    '            uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                    "        }",
                ]
            lines.append("    }")
        else:
            lines += [
                f'    def Xform "{name}"',
                "    {",
                f'        def Cube "{name}_geom"',
                "        {",
                "            double size = 1",
                f"            float3 xformOp:scale = ({sx:.4f}, {sy:.4f}, {sz:.4f})",
                f"            double3 xformOp:translate = ({px:.4f}, {py:.4f}, {pz:.4f})",
                f"            float3[] primvars:displayColor = [({r:.3f}, {g:.3f}, {b:.3f})]",
                '            uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                "        }",
                "    }",
            ]
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


# ----------------------------------------------------------- vision helpers
def detect_calibration(frame_bgr: np.ndarray, square_mm: float = 25.0) -> dict[str, Any] | None:
    """Detect ArUco markers and solve a planar homography pixel -> table meters."""
    if not hasattr(cv2, "aruco"):
        return None
    try:
        aruco = cv2.aruco
        dictionary = aruco.getPredefinedDictionary(aruco.DICT_6X6_250)
        params = aruco.DetectorParameters()
        detector = aruco.ArucoDetector(dictionary, params)
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        corners, ids, _ = detector.detectMarkers(gray)
    except Exception:
        return None
    if corners is None or len(corners) == 0:
        return None
    h, w = frame_bgr.shape[:2]
    c = np.asarray(corners[0]).reshape(4, 2).astype(np.float32)
    if c.shape[0] < 4:
        return None
    L = max(0.005, float(square_mm) / 1000.0)
    # order corners TL, TR, BR, BL in image space
    s = c.sum(axis=1)
    d = c[:, 0] - c[:, 1]
    tl = c[int(np.argmin(s))]
    br = c[int(np.argmax(s))]
    tr = c[int(np.argmax(d))]
    bl = c[int(np.argmin(d))]
    src = np.array([tl, tr, br, bl], dtype=np.float32)
    # world: +x right, +y away from camera (image up)
    dst = np.array([[-L / 2, L / 2], [L / 2, L / 2], [L / 2, -L / 2], [-L / 2, -L / 2]], dtype=np.float32)
    try:
        H = cv2.getPerspectiveTransform(src, dst)
    except Exception:
        return None
    if H is None or not np.all(np.isfinite(H)):
        return None
    cx, cy = w / 2.0, h / 2.0
    center_w = H @ np.array([cx, cy, 1.0])
    if abs(center_w[2]) < 1e-9:
        return None
    offset = np.array([center_w[0] / center_w[2], center_w[1] / center_w[2]])
    # pseudo-intrinsics for an approximate extrinsics report (not metric camera calibration)
    f = 1.2 * max(w, h)
    K = np.array([[f, 0, cx], [0, f, cy], [0, 0, 1]], dtype=np.float64)
    obj_pts = np.array(
        [[[-L / 2, L / 2, 0], [L / 2, L / 2, 0], [L / 2, -L / 2, 0], [-L / 2, -L / 2, 0]]],
        dtype=np.float64,
    )
    pose = None
    try:
        ok, rvec, tvec = cv2.solvePnP(obj_pts, src.astype(np.float64).reshape(-1, 1, 2), K, None, flags=cv2.SOLVEPNP_IPPE)
        if ok:
            pose = {
                "rvec": [float(x) for x in rvec.reshape(-1)],
                "tvec_m": [float(x) for x in tvec.reshape(-1)],
                "assumed_intrinsics_fx": float(f),
            }
    except Exception:
        pose = None
    marker_ids = [int(x) for x in (ids.reshape(-1) if ids is not None else [])]
    return {
        "H": H,
        "offset": offset,
        "marker_ids": marker_ids,
        "marker_corner_px": [[float(x), float(y)] for x, y in src],
        "square_m": L,
        "marker_px_area": float(cv2.contourArea(src)),
        "extrinsics_estimate": pose,
        "rms_reproj_px": None,
    }


def map_pixel(u: float, v: float, w: int, h: int, calib: dict[str, Any] | None) -> tuple[float, float]:
    if calib is not None:
        H = calib["H"]
        p = H @ np.array([u, v, 1.0], dtype=np.float64)
        if abs(p[2]) > 1e-9:
            x = p[0] / p[2] - calib["offset"][0]
            y = p[1] / p[2] - calib["offset"][1]
            if math.isfinite(x) and math.isfinite(y):
                return float(x), float(y)
    x = (u - w / 2.0) * (IMAGE_FOV_WIDTH_M / max(1, w))
    y = -(v - h / 2.0) * (IMAGE_FOV_HEIGHT_M / max(1, h))
    return float(x), float(y)


def detect_color_blobs(frame_bgr: np.ndarray) -> list[dict[str, Any]]:
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    h, w = frame_bgr.shape[:2]
    min_area = max(180, int(0.0012 * w * h))
    k_open = np.ones((5, 5), np.uint8)
    k_close = np.ones((7, 7), np.uint8)
    out: list[dict[str, Any]] = []
    for cdef in COLOR_DEFS:
        mask = np.zeros((h, w), dtype=np.uint8)
        for lo, hi in cdef["ranges"]:
            mask |= cv2.inRange(
                hsv,
                np.array([lo, cdef["s_min"], cdef["v_min"]], dtype=np.uint8),
                np.array([hi, 255, 255], dtype=np.uint8),
            )
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k_open)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k_close)
        n, _, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area < min_area or area > 0.35 * w * h:
                continue
            bw = int(stats[i, cv2.CC_STAT_WIDTH])
            bh = int(stats[i, cv2.CC_STAT_HEIGHT])
            if max(bw, bh) / max(1, min(bw, bh)) > 5.0:
                continue
            fill = area / max(1, bw * bh)
            if fill < 0.30:
                continue
            u, v = float(centroids[i][0]), float(centroids[i][1])
            out.append({
                "color": cdef["key"], "u": u, "v": v, "area": area,
                "bbox": [int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP]), bw, bh],
                "fill": float(fill),
            })
    return out


def detect_container(frame_bgr: np.ndarray) -> dict[str, Any] | None:
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    h, w = frame_bgr.shape[:2]
    mask = cv2.inRange(hsv, np.array([0, 0, 165], np.uint8), np.array([179, 55, 255], np.uint8))
    k = np.ones((5, 5), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    for cnt in contours:
        area = float(cv2.contourArea(cnt))
        if area < 0.010 * w * h or area > 0.45 * w * h:
            continue
        x, y, bw, bh = cv2.boundingRect(cnt)
        if bw < 0.08 * w or bh < 0.08 * h:
            continue
        ar = bw / max(1, bh)
        if ar < 0.35 or ar > 3.0:
            continue
        fill = area / max(1, bw * bh)
        if fill < 0.42:
            continue
        if best is None or area > best["area"]:
            best = {
                "u": float(x + bw / 2.0), "v": float(y + bh / 2.0),
                "bbox": [int(x), int(y), int(bw), int(bh)],
                "area": area, "fill": float(fill),
            }
    return best


# --------------------------------------------------------- natural language
COLOR_WORD_MAP = {
    "黄": "yellow", "yellow": "yellow",
    "橙": "orange", "orange": "orange", "橘": "orange",
    "红": "red", "red": "red",
    "绿": "green", "green": "green",
    "蓝": "blue", "blue": "blue",
    "紫": "purple", "purple": "purple",
}
BASKET_WORDS = ("篮", "筐", "盆", "basket", "bin", "container", "容器")
BOX_WORDS = ("盒子", "箱子", "方盒", "box")

DIR_WORDS = [
    ("左", ("左", "left")), ("右", ("右", "right")),
    ("前", ("前", "front")), ("后", ("后", "back", "rear")),
    ("上", ("上", "up")), ("下", ("下", "down")),
]


def _find_color_word(text: str) -> str | None:
    low = text.lower()
    hits: list[tuple[int, str]] = []
    for word, key in COLOR_WORD_MAP.items():
        idx = low.find(word)
        if idx >= 0:
            hits.append((idx, key))
    if not hits:
        return None
    hits.sort()
    return hits[0][1]


def _parse_distance_m(text: str, default: float = 0.05) -> float:
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(cm|厘米|公分)", text, re.IGNORECASE)
    if m:
        return float(m.group(1)) / 100.0
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(mm|毫米)", text, re.IGNORECASE)
    if m:
        return float(m.group(1)) / 1000.0
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(m|米)(?![米])", text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    if re.search(r"(\d+(?:\.\d+)?)", text):
        m2 = re.search(r"(\d+(?:\.\d+)?)", text)
        v = float(m2.group(1))
        return v / 100.0 if v > 3 else v
    return default


def _parse_xy(text: str, default: tuple[float, float] = (0.0, 0.0)) -> tuple[float, float] | None:
    m = re.search(r"[\(（\[]\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)\s*[\)）\]]", text)
    if not m:
        m = re.search(r"(?:x|X)\s*[=:：]\s*(-?\d+(?:\.\d+)?)\s*[,，\s]+\s*(?:y|Y)\s*[=:：]\s*(-?\d+(?:\.\d+)?)", text)
    if not m:
        m = re.search(r"坐标\s*[:：]?\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)", text)
    if m:
        return float(m.group(1)), float(m.group(2))
    return None


def _keyword_position(text: str) -> tuple[float, float] | None:
    low = text.lower()
    x = y = None
    if any(w in low for w in ("左边", "左侧", "最左", "往左", "left")) or low.strip().startswith("左"):
        x = -0.22
    if any(w in low for w in ("右边", "右侧", "最右", "往右", "right")) or low.strip().startswith("右"):
        x = 0.16
    if any(w in low for w in ("中间", "中央", "正中", "center", "centre")):
        x = 0.0
    if any(w in low for w in ("前面", "前方", "靠前", "front")):
        y = -0.11
    if any(w in low for w in ("后面", "后方", "靠后", "back")):
        y = 0.11
    if x is None and y is None:
        return None
    return (0.0 if x is None else x, 0.0 if y is None else y)



def _split_clauses(text: str) -> list[str]:
    """Split an instruction on Chinese/ASCII separators while keeping "(x, y)"
    coordinate tuples intact."""
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(text or "")
    while i < n:
        ch = text[i]
        if ch in "([（":
            depth += 1
        elif ch in ")]）":
            depth = max(0, depth - 1)
        if depth == 0 and ch in "，,；;。\n":
            seg = "".join(buf).strip()
            if seg:
                out.append(seg)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    seg = "".join(buf).strip()
    if seg:
        out.append(seg)
    return out


def parse_text_scene(description: str, objects_json: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse a natural description (and/or objects_json) into a scene layout."""
    used: set[str] = set()
    objects: list[dict[str, Any]] = []
    container = dict(DEFAULT_BASKET)
    container = {"name": "white_basket", "label": "白色篮子", "pos": list(container["pos"]),
                 "size": list(container["size"]), "rgba": list(container["rgba"]), "role": "container"}
    notes: dict[str, Any] = {"source": "text"}

    # explicit objects_json has priority
    if objects_json and str(objects_json).strip():
        try:
            data = json.loads(objects_json)
            items = data.get("objects") if isinstance(data, dict) else data
            if isinstance(items, list) and items:
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    nm = _sanitize_name(raw.get("name"), "block")
                    pos = raw.get("pos") or [0.0, 0.0, 0.0257]
                    try:
                        pos = [float(pos[0]), float(pos[1]), float(pos[2]) if len(pos) > 2 else 0.0257]
                    except Exception:
                        pos = [0.0, 0.0, 0.0257]
                    size = raw.get("size") or BLOCK_DEFAULT_SIZE
                    try:
                        size = [max(0.01, float(size[0])), max(0.01, float(size[1])), max(0.01, float(size[2]))]
                    except Exception:
                        size = list(BLOCK_DEFAULT_SIZE)
                    rgba = raw.get("rgba") or _norm_color_rgba(_find_color_word(nm) or "yellow")
                    if nm == "white_basket" or raw.get("role") == "container":
                        container.update({"pos": [pos[0], pos[1], 0.0], "size": size, "rgba": list(rgba)})
                        continue
                    nm = _ensure_unique(nm, used)
                    objects.append({
                        "name": nm, "label": raw.get("label") or nm,
                        "pos": pos, "size": size, "rgba": [float(x) for x in rgba][:4], "role": "block",
                        "source": "objects_json",
                    })
                notes["source"] = "objects_json"
                if not any(o["name"] == "yellow_block" for o in objects):
                    objects.insert(0, _block_entry("yellow_block", "yellow_block", DEFAULT_BLOCKS[0]["pos"], BLOCK_DEFAULT_SIZE, DEFAULT_BLOCKS[0]["rgba"], "default"))
                used.add("yellow_block")
                objects.append(container)
                return objects, notes
        except Exception as e:
            notes["objects_json_error"] = str(e)[:200]

    desc = (description or "").strip()
    if not desc:
        objects = [
            _block_entry("yellow_block", "黄积木", DEFAULT_BLOCKS[0]["pos"], DEFAULT_BLOCKS[0]["size"], DEFAULT_BLOCKS[0]["rgba"], "default"),
            _block_entry("orange_block", "橙积木", DEFAULT_BLOCKS[1]["pos"], DEFAULT_BLOCKS[1]["size"], DEFAULT_BLOCKS[1]["rgba"], "default"),
            container,
        ]
        notes["source"] = "default"
        return objects, notes

    clauses = _split_clauses(re.sub(r"以及|并且|和| and ", ",", desc))
    parsed: list[dict[str, Any]] = []
    for clause in clauses:
        low = clause.lower()
        pos_xy = _parse_xy(clause)
        if any(w in low for w in BASKET_WORDS):
            if pos_xy is None:
                pos_xy = _keyword_position(clause)
            if pos_xy is not None:
                container["pos"] = [float(pos_xy[0]), float(pos_xy[1]), 0.0]
            continue
        color = _find_color_word(clause)
        is_box = any(w in low for w in BOX_WORDS)
        is_block = any(w in low for w in ("方块", "积木", "块", "block", "cube", "物体"))
        if color is None and not is_block and not is_box:
            continue
        if color is None:
            color = "yellow"
        if pos_xy is None:
            pos_xy = _keyword_position(clause)
        if pos_xy is None:
            pos_xy = (0.0, 0.0)
        parsed.append({"color": color, "pos": pos_xy, "is_box": is_box})

    for item in parsed:
        color = item["color"]
        cdef = COLOR_BY_KEY.get(color, COLOR_DEFS[0])
        is_box = item["is_box"]
        base_name = f"{color}_box" if is_box else cdef["body"]
        name = _ensure_unique(base_name, used)
        size = list(BOX_DEFAULT_SIZE if is_box else BLOCK_DEFAULT_SIZE)
        rgba = _norm_color_rgba(color)
        x, y = item["pos"]
        x = max(-0.42, min(0.34, float(x)))
        y = max(-0.22, min(0.22, float(y)))
        zh = _zh_color(color)
        label = f"{zh}{'盒子' if is_box else '方块'}"
        if name != base_name:
            label += f" {name.rsplit('_', 1)[-1]}"
        objects.append(_block_entry(name, label, [x, y, size[2] / 2.0], size, rgba, "text"))

    if not any(o["name"] == "yellow_block" for o in objects):
        objects.insert(0, _block_entry("yellow_block", "黄积木", DEFAULT_BLOCKS[0]["pos"], DEFAULT_BLOCKS[0]["size"], DEFAULT_BLOCKS[0]["rgba"], "default"))
        used.add("yellow_block")
    objects.append(container)
    notes["source"] = "text"
    return objects, notes


def _block_entry(name: str, label: str, pos: list[float], size: list[float], rgba: list[float], source: str) -> dict[str, Any]:
    return {
        "name": name, "label": label,
        "pos": [float(pos[0]), float(pos[1]), float(pos[2])],
        "size": [float(size[0]), float(size[1]), float(size[2])],
        "rgba": [float(rgba[0]), float(rgba[1]), float(rgba[2]), float(rgba[3]) if len(rgba) > 3 else 1.0],
        "role": "block", "source": source,
    }


def parse_instruction_ops(instruction: str, objects: list[dict[str, Any]]) -> dict[str, Any]:
    """Turn a Chinese/English edit instruction into objects-API operations."""
    update: list[dict[str, Any]] = []
    add: list[dict[str, Any]] = []
    container_pos: list[float] | None = None
    text = (instruction or "").strip()
    if not text:
        return {"update": update, "add": add, "remove": [], "container_pos": container_pos}
    clauses = _split_clauses(re.sub(r"然后|并且| and ", ",", text))
    block_names = [o["name"] for o in objects if o.get("role") != "container"]
    container = next((o for o in objects if o.get("role") == "container" or o.get("name") == "white_basket"), None)

    def find_target(clause: str) -> dict[str, Any] | None:
        low = clause.lower()
        for o in objects:
            if o["name"].lower() in low:
                return o
        if any(w in low for w in BASKET_WORDS):
            return container
        color = _find_color_word(clause)
        if color:
            for o in objects:
                if o["name"].startswith(color):
                    return o
            if color == "yellow" and any(o["name"] == "yellow_block" for o in objects):
                return next(o for o in objects if o["name"] == "yellow_block")
        # try labels like 红方块/蓝盒子
        return None

    for clause in clauses:
        low = clause.lower()
        shift_all = any(w in low for w in ("整体", "所有物体", "全部物体", "全部", "所有", "all"))
        dist = _parse_distance_m(clause, default=0.05)
        xy = _parse_xy(clause)
        dx = dy = dz = 0.0
        moved = False
        for zh_dir, words in DIR_WORDS:
            for wd in words:
                if wd in low:
                    if zh_dir == "左":
                        dx -= dist
                    elif zh_dir == "右":
                        dx += dist
                    elif zh_dir == "前":
                        dy -= dist
                    elif zh_dir == "后":
                        dy += dist
                    elif zh_dir == "上":
                        dz += dist
                    elif zh_dir == "下":
                        dz -= dist
                    moved = True
                    break
            if moved:
                break
        if shift_all and (moved or xy is not None):
            for o in objects:
                if o.get("role") == "container":
                    x, y = float(o["pos"][0]), float(o["pos"][1])
                    nx = max(-0.42, min(0.34, x + (dx if xy is None else 0.0)))
                    ny = max(-0.22, min(0.22, y + (dy if xy is None else 0.0)))
                    container_pos = [nx, ny]
                else:
                    x, y, z = [float(v) for v in o["pos"]]
                    size = o.get("size") or BLOCK_DEFAULT_SIZE
                    if xy is not None:
                        x, y = xy
                    else:
                        x = max(-0.42, min(0.34, x + dx))
                        y = max(-0.22, min(0.22, y + dy))
                        z = max(float(size[2]) / 2.0, min(0.30, z + dz))
                    update.append({"name": o["name"], "pos": [x, y, z]})
            continue
        target = find_target(clause)
        if target is not None:
            x, y, z = [float(v) for v in target["pos"]]
            if xy is not None:
                nx, ny = xy
                nz = z
            else:
                nx, ny, nz = x + dx, y + dy, z + dz
            nx = max(-0.42, min(0.34, nx))
            ny = max(-0.22, min(0.22, ny))
            if target.get("role") == "container":
                container_pos = [nx, ny]
            else:
                size = target.get("size") or BLOCK_DEFAULT_SIZE
                nz = max(float(size[2]) / 2.0, min(0.30, nz))
                update.append({"name": target["name"], "pos": [nx, ny, nz]})
            continue
        color = _find_color_word(clause)
        if color and any(w in low for w in ("放", "加", "添加", "add", "place", "创建")):
            cdef = COLOR_BY_KEY.get(color, COLOR_DEFS[0])
            if xy is None:
                xy = _keyword_position(clause) or (0.0, 0.0)
            is_box = any(w in low for w in BOX_WORDS)
            size = list(BOX_DEFAULT_SIZE if is_box else BLOCK_DEFAULT_SIZE)
            used = {o["name"] for o in objects}
            nm = _ensure_unique(f"{color}_box" if is_box else cdef["body"], used)
            base = nm.rsplit("_", 1)[0] if nm[-1].isdigit() else nm
            add.append({
                "name": nm, "label": f"{_zh_color(color)}{'盒子' if is_box else '方块'}",
                "pos": [float(xy[0]), float(xy[1]), size[2] / 2.0],
                "size": size, "rgba": _norm_color_rgba(color),
            })
    return {"update": update, "add": add, "remove": [], "container_pos": container_pos}


def _global_shift_from_description(description: str) -> tuple[float, float]:
    text = description or ""
    if not any(w in text for w in ("整体", "所有", "全部", "all")):
        return 0.0, 0.0
    dx = dy = 0.0
    if any(w in text for w in ("左", "left")):
        dx -= 0.04
    if any(w in text for w in ("右", "right")):
        dx += 0.04
    if any(w in text for w in ("前", "front")):
        dy -= 0.04
    if any(w in text for w in ("后", "back")):
        dy += 0.04
    return dx, dy


# ---------------------------------------------------------------- service
class TwinModelingService:
    model_cfg = None
    agent = None

    def __init__(self, runtime_dir: str | Path):
        self.runtime_dir = Path(runtime_dir)
        self.twin_dir = self.runtime_dir / "twin"
        self.twin_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._projects: dict[str, dict[str, Any]] = {}
        self._internal: dict[str, dict[str, Any]] = {}
        self._active_id: str | None = None
        self._load_all()

    # ----------------------------------------------------------- persistence
    def _load_all(self):
        active_file = self.twin_dir / "active.json"
        if active_file.exists():
            try:
                self._active_id = json.loads(active_file.read_text(encoding="utf-8")).get("active_id")
            except Exception:
                self._active_id = None
        for pj in sorted(self.twin_dir.glob("*/project.json")):
            try:
                data = json.loads(pj.read_text(encoding="utf-8"))
                pid = data.get("id") or pj.parent.name
                data["id"] = pid
                self._projects[pid] = data
                internal_file = pj.parent / "internal.json"
                if internal_file.exists():
                    try:
                        self._internal[pid] = json.loads(internal_file.read_text(encoding="utf-8"))
                    except Exception:
                        self._internal[pid] = {}
                else:
                    self._internal[pid] = {}
            except Exception:
                continue
        if "default_lab_twin" not in self._projects or not (self._project_dir("default_lab_twin") / "scene.xml").exists():
            self._create_default_project()
        if not self._active_id or self._active_id not in self._projects:
            self._active_id = "default_lab_twin"
        self._save_active()

    def _save_active(self):
        active_file = self.twin_dir / "active.json"
        tmp = active_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"active_id": self._active_id}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(active_file)

    def _project_dir(self, pid: str) -> Path:
        return self.twin_dir / pid

    def _save_project(self, pid: str):
        pdir = self._project_dir(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        proj = self._projects[pid]
        tmp = pdir / "project.json.tmp"
        tmp.write_text(json.dumps(proj, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(pdir / "project.json")
        internal = self._internal.get(pid, {})
        tmp2 = pdir / "internal.json.tmp"
        tmp2.write_text(json.dumps(internal, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp2.replace(pdir / "internal.json")
        scene_json = pdir / "scene.json"
        scene_json.write_text(json.dumps({
            "id": pid, "name": proj.get("name"), "description": proj.get("description"),
            "objects": proj.get("objects"), "bases": proj.get("bases"),
            "table_size": proj.get("table_size"), "stats": proj.get("stats"),
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    def _public(self, pid: str) -> dict[str, Any]:
        proj = copy.deepcopy(self._projects[pid])
        proj["is_active"] = (pid == self._active_id)
        proj.setdefault("previews", {
            "persp": f"/api/twin/{pid}/file/persp",
            "top": f"/api/twin/{pid}/file/top",
            "overlay": f"/api/twin/{pid}/file/overlay",
        })
        proj.setdefault("download_url", f"/api/twin/{pid}/download")
        proj.setdefault("xml_url", f"/api/twin/{pid}/file/xml")
        proj.setdefault("usd_url", f"/api/twin/{pid}/file/usd")
        proj.setdefault("table_size", list(DEFAULT_TABLE_SIZE))
        return proj

    # ----------------------------------------------------------------- assets
    def _copy_meshes(self, dest_meshes: Path):
        dest_meshes.mkdir(parents=True, exist_ok=True)
        if MESHES_DIR.exists():
            for stl in MESHES_DIR.glob("*.STL"):
                target = dest_meshes / stl.name
                if not target.exists() or target.stat().st_size != stl.stat().st_size:
                    shutil.copy2(stl, target)

    def _extract_template_objects(self) -> list[dict[str, Any]]:
        objects: list[dict[str, Any]] = []
        try:
            m = mujoco.MjModel.from_xml_path(str(TEMPLATE_XML))
            for block, label, color in (("yellow_block", "黄积木", "yellow"), ("orange_block", "橙积木", "orange")):
                bid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, block)
                if bid < 0:
                    continue
                pos = [float(x) for x in m.body_pos[bid]]
                gid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, f"{block}_g")
                half = [float(x) for x in m.geom_size[gid]] if gid >= 0 else [s / 2 for s in BLOCK_DEFAULT_SIZE]
                rgba = [float(x) for x in m.geom_rgba[gid]] if gid >= 0 else list(_norm_color_rgba(color))
                objects.append(_block_entry(block, label, pos, [h * 2 for h in half], rgba, "template"))
            bas = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "white_basket")
            if bas >= 0:
                objects.append({
                    "name": "white_basket", "label": "白色篮子",
                    "pos": [float(m.body_pos[bas][0]), float(m.body_pos[bas][1]), 0.0],
                    "size": list(DEFAULT_BASKET["size"]), "rgba": list(DEFAULT_BASKET["rgba"]),
                    "role": "container",
                })
        except Exception:
            objects = [
                _block_entry("yellow_block", "黄积木", DEFAULT_BLOCKS[0]["pos"], DEFAULT_BLOCKS[0]["size"], DEFAULT_BLOCKS[0]["rgba"], "template"),
                _block_entry("orange_block", "橙积木", DEFAULT_BLOCKS[1]["pos"], DEFAULT_BLOCKS[1]["size"], DEFAULT_BLOCKS[1]["rgba"], "template"),
                {"name": "white_basket", "label": "白色篮子", "pos": list(DEFAULT_BASKET["pos"]),
                 "size": list(DEFAULT_BASKET["size"]), "rgba": list(DEFAULT_BASKET["rgba"]), "role": "container"},
            ]
        return objects

    def _extract_bases(self) -> dict[str, Any]:
        try:
            root = ET.parse(str(TEMPLATE_XML)).getroot()
            wb = root.find("worldbody")
            bases = {}
            for bname in ("baseL", "baseR"):
                el = _find_body(wb, bname) if wb is not None else None
                if el is not None and el.get("pos"):
                    bases[bname] = [float(x) for x in el.get("pos").split()[:3]]
            if bases:
                return bases
        except Exception:
            pass
        return {"baseL": [-0.5, 0.0, 0.0], "baseR": [0.6, 0.0, 0.0]}

    def _create_default_project(self):
        pid = "default_lab_twin"
        pdir = self._project_dir(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        self._copy_meshes(pdir / "meshes")
        shutil.copy2(TEMPLATE_XML, pdir / "scene.xml")
        objects = self._extract_template_objects()
        bases = self._extract_bases()
        proj = {
            "id": pid,
            "name": "默认实验室桌面（双臂 PiPER）",
            "description": "内置真实双臂 PiPER 桌面场景模板：yellow_block / orange_block / white_basket",
            "status": "done", "progress": 100, "stage_text": "内置模板场景已就绪",
            "created_at": time.time(),
            "stats": {"frames": 0, "objects_found": len([o for o in objects if o.get("role") != "container"]),
                      "calibrated": False, "method": "内置 MuJoCo 模板（真实双臂 PiPER 桌面）"},
            "objects": objects, "bases": bases, "table_size": list(DEFAULT_TABLE_SIZE),
        }
        self._projects[pid] = proj
        self._internal[pid] = {"overlay_mode": "schematic", "source": "template"}
        try:
            (pdir / "scene.usda").write_text(build_usda(objects, bases), encoding="utf-8")
            self._render_previews(pdir / "scene.xml", pdir)
            overlay = self._draw_schematic(objects, bases, title="default_lab_twin (template)")
            (pdir / "preview_overlay.jpg").write_bytes(_encode_jpeg(overlay))
        except Exception as e:
            proj["stage_text"] = f"模板预览渲染异常：{e}"
        self._save_project(pid)

    def _render_previews(self, xml_path: Path, pdir: Path) -> None:
        m = mujoco.MjModel.from_xml_path(str(xml_path))
        d = mujoco.MjData(m)
        mujoco.mj_forward(m, d)
        renderer = mujoco.Renderer(m, height=360, width=640)
        try:
            for cam_name, fname in (("persp", "preview_persp.jpg"), ("topcam", "preview_top.jpg")):
                cid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_CAMERA, cam_name)
                if cid < 0:
                    continue
                renderer.update_scene(d, camera=cid)
                img = renderer.render()
                (pdir / fname).write_bytes(_encode_jpeg(img[:, :, ::-1]))
        finally:
            renderer.close()

    # ---------------------------------------------------------------- overlay
    def _draw_schematic(self, objects: list[dict[str, Any]], bases: dict[str, Any], title: str = "scene layout") -> np.ndarray:
        W, H = 640, 360
        img = np.full((H, W, 3), (32, 34, 40), dtype=np.uint8)
        # table region: x in [-0.45, 0.45], y in [-0.35, 0.35]
        tx0, tx1 = 40, W - 40
        ty0, ty1 = 60, H - 20
        cv2.rectangle(img, (tx0, ty0), (tx1, ty1), (90, 120, 110), -1)
        cv2.rectangle(img, (tx0, ty0), (tx1, ty1), (200, 210, 205), 2)

        def to_px(x: float, y: float) -> tuple[int, int]:
            u = int(tx0 + (x + 0.45) / 0.90 * (tx1 - tx0))
            v = int(ty0 + (0.35 - y) / 0.70 * (ty1 - ty0))
            return u, v

        for bname, bpos in (bases or {}).items():
            u, v = to_px(float(bpos[0]), float(bpos[1]))
            cv2.circle(img, (u, v), 14, (180, 180, 190), -1)
            cv2.putText(img, bname, (u - 22, v + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (230, 230, 235), 1, cv2.LINE_AA)
        for obj in objects:
            try:
                x, y = float(obj["pos"][0]), float(obj["pos"][1])
                sx, sy = float(obj["size"][0]), float(obj["size"][1])
                rgba = obj.get("rgba") or [0.6, 0.6, 0.6, 1.0]
            except Exception:
                continue
            bgr = (int(255 * rgba[2]), int(255 * rgba[1]), int(255 * rgba[0]))
            u0, v0 = to_px(x - sx / 2, y + sy / 2)
            u1, v1 = to_px(x + sx / 2, y - sy / 2)
            if obj.get("role") == "container":
                cv2.rectangle(img, (u0, v0), (u1, v1), bgr, 2)
            else:
                cv2.rectangle(img, (u0, v0), (u1, v1), bgr, -1)
                cv2.rectangle(img, (u0, v0), (u1, v1), (20, 20, 20), 1)
            cv2.putText(img, f"{obj['name']} ({x:.2f},{y:.2f})", (max(2, u0 - 10), max(14, v0 - 5)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.36, (240, 240, 240), 1, cv2.LINE_AA)
        cv2.putText(img, title, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (250, 250, 250), 1, cv2.LINE_AA)
        cv2.putText(img, "top view schematic  x: -0.45..0.45m  y: -0.35..0.35m", (12, 46),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, (200, 200, 200), 1, cv2.LINE_AA)
        return img

    def _draw_detection_overlay(self, frame: np.ndarray, used: list[dict[str, Any]], calib_info: dict[str, Any]) -> np.ndarray:
        img = frame.copy()
        fs = max(0.6, min(2.0, img.shape[1] / 2000.0))
        th = max(1, int(round(fs * 1.4)))
        for det in used:
            x, y, w, h = [int(v) for v in det["bbox"]]
            cv2.rectangle(img, (x, y), (x + w, y + h), (0, 235, 60), th)
            lbl = f"{det['name']} ({det['pos'][0]:.2f},{det['pos'][1]:.2f})"
            (tw, tht), _ = cv2.getTextSize(lbl, cv2.FONT_HERSHEY_SIMPLEX, fs * 0.8, th)
            lx = max(2, min(img.shape[1] - tw - 4, x))
            ly = max(tht + 8, y - 6)
            cv2.rectangle(img, (lx - 3, ly - tht - 5), (lx + tw + 3, ly + 5), (20, 40, 20), -1)
            cv2.putText(img, lbl, (lx, ly), cv2.FONT_HERSHEY_SIMPLEX, fs * 0.8, (80, 255, 110), th, cv2.LINE_AA)
        mode_txt = "ArUco calibrated" if calib_info.get("calibrated") else "fallback table plane"
        cv2.putText(img, f"detect: {mode_txt}", (10, img.shape[0] - 12),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        if calib_info.get("calibrated"):
            for cx, cy in calib_info.get("marker_corner_px", []):
                cv2.circle(img, (int(cx), int(cy)), 4, (0, 200, 255), -1)
        return img

    # ------------------------------------------------------------- public API
    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [self._public(pid) for pid in self._projects]
            items.sort(key=lambda p: (0 if p["id"] == "default_lab_twin" else 1, p.get("created_at", 0)))
            items.sort(key=lambda p: (not p.get("is_active", False), p.get("created_at", 0)))
            return items

    def get_project(self, pid: str) -> dict[str, Any]:
        with self._lock:
            if pid not in self._projects:
                raise KeyError(f"场景项目不存在: {pid}")
            return self._public(pid)

    def active_project(self) -> dict[str, Any]:
        with self._lock:
            if not self._active_id or self._active_id not in self._projects:
                self._active_id = "default_lab_twin"
            return {"active_id": self._active_id, "project": self._public(self._active_id)}

    def active_id(self) -> str:
        with self._lock:
            return self._active_id or "default_lab_twin"

    def set_active(self, pid: str) -> str:
        with self._lock:
            if pid not in self._projects:
                raise KeyError(f"场景项目不存在: {pid}")
            self._active_id = pid
            self._save_active()
            return self._active_id

    # ------------------------------------------------------------ create flow
    def _resolve_model_opts(self, model_opts: dict[str, Any] | None) -> dict[str, Any]:
        base = None
        if self.model_cfg is not None:
            try:
                base = self.model_cfg.get()["modeling"]
            except Exception:
                base = None
        merged: dict[str, Any] = {**DEFAULT_MODELING_CONFIG, **(base or {}), **(model_opts or {})}
        return clean_modeling_cfg(merged, DEFAULT_MODELING_CONFIG)

    def create_project(self, name: str, description: str = "", files: list[tuple[str, bytes]] | None = None,
                       square_mm: float = 25.0, mode: str = "auto_cv", objects_json: str = "",
                       model_opts: dict[str, Any] | None = None) -> dict[str, Any]:
        files = files or []
        resolved_mopts = self._resolve_model_opts(model_opts)
        with self._lock:
            pid = "twin_" + uuid.uuid4().hex[:8]
            pdir = self._project_dir(pid)
            uploads = pdir / "uploads"
            uploads.mkdir(parents=True, exist_ok=True)
            self._copy_meshes(pdir / "meshes")
            proj: dict[str, Any] = {
                "id": pid, "name": name or "未命名场景", "description": description or "",
                "status": "running", "progress": 5, "stage_text": "已接收上传文件，准备处理",
                "created_at": time.time(),
                "stats": {"frames": 0, "objects_found": 0, "calibrated": False, "method": "待处理"},
                "objects": [], "bases": self._extract_bases(), "table_size": list(DEFAULT_TABLE_SIZE),
                "modeling_config": resolved_mopts,
            }
            self._projects[pid] = proj
            self._internal[pid] = {"overlay_mode": "schematic", "source": "pending", "model_opts": resolved_mopts}
            self._save_project(pid)

        try:
            result = self._run_pipeline(pid, pdir, uploads, name, description, files, float(square_mm or 25.0), mode, objects_json)
            with self._lock:
                proj = self._projects[pid]
                proj.update(result)
                proj["status"] = "done"
                proj["progress"] = 100
                self._save_project(pid)
                return self._public(pid)
        except Exception as e:
            with self._lock:
                proj = self._projects[pid]
                proj["status"] = "failed"
                proj["stage_text"] = f"建模失败：{str(e)[:300]}"
                proj["error"] = str(e)[:500]
                self._save_project(pid)
                return self._public(pid)

    def _run_pipeline(self, pid: str, pdir: Path, uploads: Path, name: str, description: str,
                      files: list[tuple[str, bytes]], square_mm: float, mode: str,
                      objects_json: str) -> dict[str, Any]:
        def stage(pct: float, text: str):
            with self._lock:
                self._projects[pid]["progress"] = pct
                self._projects[pid]["stage_text"] = text

        # 1) persist uploads + decode frames
        stage(12, "保存上传文件并抽取视频帧")
        frames: list[tuple[str, np.ndarray]] = []
        upload_names: list[str] = []
        for fname, data in files:
            safe = _sanitize_name(Path(fname).stem, "upload") + Path(fname).suffix.lower()
            if Path(fname).suffix.lower() in VIDEO_EXTS:
                safe = _sanitize_name(Path(fname).stem, "upload") + Path(fname).suffix.lower()
            dest = uploads / safe
            dest.write_bytes(data)
            upload_names.append(safe)
            if dest.suffix.lower() in VIDEO_EXTS:
                for fp in self._extract_video_frames(dest, uploads)[:12]:
                    img = _read_image(fp)
                    if img is not None:
                        frames.append((fp.name, img))
            else:
                img = _imread_bytes(data)
                if img is not None:
                    frames.append((safe, img))
        internal = self._internal[pid]
        internal["uploads"] = upload_names
        mopts = internal.get("model_opts") or self._resolve_model_opts(None)
        model_engine = mopts.get("model_engine", "cv_color")
        calib_mode = mopts.get("calibration_mode", "aruco")
        prim_type = mopts.get("primitive_type", "auto")
        motion_stats: dict[str, Any] = {"used": False, "kept": 0, "skipped": 0}

        bases = self._extract_bases()
        container = {"name": "white_basket", "label": "白色篮子", "pos": list(DEFAULT_BASKET["pos"]),
                     "size": list(DEFAULT_BASKET["size"]), "rgba": list(DEFAULT_BASKET["rgba"]), "role": "container"}
        calib_info: dict[str, Any] = {"calibrated": False, "method": "颜色块检测+桌面平面估计"}
        overlay_img: np.ndarray | None = None
        calib_payload: dict[str, Any] = {}

        calib_frames: list[Any] = []
        if frames:
            stage(28, f"共 {len(frames)} 帧，执行 ArUco 标定检测")
            calib_frames: list[dict[str, Any] | None] = []
            any_calib = False
            for fname, frame in frames[:4]:
                cal = detect_calibration(frame, square_mm) if (mode in ("auto_cv", "calibrated", "aruco") and calib_mode == "aruco") else None
                calib_frames.append(cal)
                if cal is not None:
                    any_calib = True
            # extend per-frame calibration list to match frames length
            calib_frames = calib_frames + [calib_frames[-1] if calib_frames else None] * (len(frames) - len(calib_frames))
            if any_calib:
                first_cal = next(c for c in calib_frames if c is not None)
                calib_info = {
                    "calibrated": True,
                    "method": "ArUco 标定板单应变换 + 平面投影",
                    "square_mm": square_mm,
                    "marker_ids": first_cal["marker_ids"],
                    "marker_corner_px": first_cal["marker_corner_px"],
                    "scale_m_per_px": math.sqrt(first_cal["square_m"] ** 2 / max(1.0, first_cal["marker_px_area"])),
                }
                calib_payload = {
                    "calibrated": True,
                    "method": "ArUco DICT_6X6_250 planar homography",
                    "square_mm": square_mm,
                    "marker_ids": first_cal["marker_ids"],
                    "marker_corner_px": first_cal["marker_corner_px"],
                    "scale_m_per_px": round(float(math.sqrt(first_cal["square_m"] ** 2 / max(1.0, first_cal["marker_px_area"]))), 6),
                    "homography_pixel_to_table": [[float(v) for v in row] for row in first_cal["H"].tolist()],
                    "table_origin_offset_m": [float(v) for v in first_cal["offset"]],
                    "extrinsics_estimate": first_cal.get("extrinsics_estimate"),
                    "note": "单应矩阵把像素映射到以标定板物理边长 square_mm 计算的米制平面；原点已平移到图像中心（桌面中心近似）。solvePnP 外参基于假设内参，仅供诊断。",
                }
            else:
                calib_payload = {
                    "calibrated": False,
                    "method": "fallback_table_plane",
                    "assumed_table_span_m": [IMAGE_FOV_WIDTH_M, IMAGE_FOV_HEIGHT_M],
                    "note": "未检测到 ArUco 标定板，使用桌面平面近似映射（图像中心=桌面原点，桌面视场 0.70m × 0.45m），非精确标定。",
                }
            (pdir / "calibration.json").write_text(json.dumps(calib_payload, ensure_ascii=False, indent=2), encoding="utf-8")

            stage(45, "HSV 颜色块分割 + 容器检测 + 多帧融合")
            n_frames = len(frames)
            dets_by_color: dict[str, list[dict[str, Any]]] = {}
            container_dets: list[dict[str, Any]] = []
            first_frame = frames[0][1]
            fh, fw = first_frame.shape[:2]
            motion_boxes: list[list[tuple[int, int, int, int]]] = []
            if model_engine == "cv_motion" and n_frames > 1:
                stage(38, "运动前景分析：提取视频中活动目标区域（降低静态杂物误检）")
                grays = []
                for _, fr in frames:
                    small = cv2.resize(fr, (fw, fh)) if (fr.shape[1] != fw or fr.shape[0] != fh) else fr
                    grays.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
                bg = np.median(np.stack(grays, axis=0), axis=0).astype(np.uint8)
                motion_stats["used"] = True
                for gi, g in enumerate(grays):
                    diff = cv2.absdiff(g, bg)
                    m = (diff > 26).astype(np.uint8) * 255
                    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
                    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
                    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    fscale_x = frames[gi][1].shape[1] / float(fw)
                    fscale_y = frames[gi][1].shape[0] / float(fh)
                    boxes = []
                    for c in cnts:
                        if cv2.contourArea(c) >= max(1200, 0.003 * fw * fh):
                            bx, by, bw, bh = cv2.boundingRect(c)
                            boxes.append((int(bx * fscale_x), int(by * fscale_y), int(bw * fscale_x), int(bh * fscale_y)))
                    motion_boxes.append(boxes)
            elif model_engine == "cv_motion":
                motion_stats["note"] = "帧数不足 2，已自动回退静态色块检测"
            for fi, (fname, frame) in enumerate(frames):
                h, w = frame.shape[:2]
                cal = calib_frames[fi]
                for blob in detect_color_blobs(frame):
                    if blob["u"] < 0.08 * w or blob["u"] > 0.92 * w or blob["v"] < 0.08 * h or blob["v"] > 0.92 * h:
                        continue
                    wx, wy = map_pixel(blob["u"], blob["v"], w, h, cal)
                    bx0, by0, bw0, bh0 = blob["bbox"]
                    wxr, _ = map_pixel(bx0 + bw0, by0 + bh0 * 0.5, w, h, cal)
                    _, wyb = map_pixel(bx0 + bw0 * 0.5, by0 + bh0, w, h, cal)
                    pw = abs(float(wxr - wx))
                    ph = abs(float(wyb - wy))
                    if pw < 0.018 or ph < 0.018 or pw > 0.14 or ph > 0.14:
                        continue
                    if max(pw, ph) / max(1e-4, min(pw, ph)) > 3.2:
                        continue
                    if motion_stats.get("used"):
                        mw0, my0, mw1, mh1 = 0, 0, 0, 0
                        in_motion = False
                        mboxes = motion_boxes[fi] if fi < len(motion_boxes) else []
                        if mboxes:
                            u, v = blob["u"], blob["v"]
                            for bx, by, bw, bh in mboxes:
                                if (bx - 30) <= u <= (bx + bw + 30) and (by - 30) <= v <= (by + bh + 30):
                                    in_motion = True
                                    break
                            if not in_motion:
                                motion_stats["skipped"] += 1
                                continue
                        motion_stats["kept"] += 1
                    dets_by_color.setdefault(blob["color"], []).append({
                        "x": wx, "y": wy, "frame": fi, "area": blob["area"], "bbox": blob["bbox"],
                        "u": blob["u"], "v": blob["v"], "pw": pw, "ph": ph,
                    })
                cdet = detect_container(frame)
                if cdet is not None:
                    wx, wy = map_pixel(cdet["u"], cdet["v"], w, h, cal)
                    sx_m = cdet["bbox"][2] * (IMAGE_FOV_WIDTH_M / max(1, w))
                    sy_m = cdet["bbox"][3] * (IMAGE_FOV_HEIGHT_M / max(1, h))
                    container_dets.append({
                        "x": wx, "y": wy, "frame": fi, "area": cdet["area"], "bbox": cdet["bbox"],
                        "sx": sx_m, "sy": sy_m,
                    })

            def cluster_dets(dets: list[dict[str, Any]], radius: float = 0.04) -> dict[str, Any] | None:
                if not dets:
                    return None
                clusters: list[list[dict[str, Any]]] = []
                for d in sorted(dets, key=lambda x: -x["area"]):
                    placed = False
                    for cl in clusters:
                        cx = float(np.median([m["x"] for m in cl]))
                        cy = float(np.median([m["y"] for m in cl]))
                        if math.hypot(d["x"] - cx, d["y"] - cy) <= radius:
                            cl.append(d)
                            placed = True
                            break
                    if not placed:
                        clusters.append([d])
                clusters.sort(key=lambda cl: (len(cl), max(m["area"] for m in cl)), reverse=True)
                best = clusters[0]
                need = max(1, int(math.ceil(0.30 * n_frames))) if n_frames > 1 else 1
                if len(best) < need and n_frames > 1:
                    # accept a lower-frequency cluster only if nothing else exists and support >= 1
                    if len(best) < 1:
                        return None
                return {
                    "x": float(np.median([m["x"] for m in best])),
                    "y": float(np.median([m["y"] for m in best])),
                    "count": len(best),
                    "area": float(np.median([m["area"] for m in best])),
                    "bbox": max(best, key=lambda m: m["area"])["bbox"],
                    "frame": best[0]["frame"],
                }

            blocks_found: list[dict[str, Any]] = []
            used_dets: list[dict[str, Any]] = []
            for color_key, dets in dets_by_color.items():
                fused = cluster_dets(dets)
                if fused is None:
                    continue
                cdef = COLOR_BY_KEY[color_key]
                x = max(-0.42, min(0.34, fused["x"]))
                y = max(-0.22, min(0.22, fused["y"]))
                _mem = [m for m in dets_by_color[color_key] if m.get("pw")]
                _ws = [m["pw"] for m in _mem] or [BLOCK_DEFAULT_SIZE[0]]
                _hs = [m["ph"] for m in _mem] or [BLOCK_DEFAULT_SIZE[1]]
                size = [round(min(0.10, max(0.03, float(np.median(_ws)))), 4), round(min(0.10, max(0.03, float(np.median(_hs)))), 4), 0.05]
                entry = _block_entry(
                    _ensure_unique(cdef["body"], {o["name"] for o in blocks_found}),
                    f"{cdef['zh']}积木", [x, y, size[2] / 2.0], size, cdef["rgba"], "vision",
                )
                entry["confidence"] = round(min(1.0, fused["count"] / max(1, n_frames)), 3)
                blocks_found.append(entry)
                used_dets.append({
                    "name": entry["name"], "bbox": fused["bbox"], "pos": [x, y], "color": color_key,
                })

            # container fusion
            if container_dets:
                cf = cluster_dets(container_dets, radius=0.08)
                if cf is not None:
                    cx = max(-0.30, min(0.30, cf["x"]))
                    cy = max(-0.18, min(0.18, cf["y"]))
                    med_sx = float(np.median([m["sx"] for m in container_dets if m["frame"] == cf["frame"]] or [0.33]))
                    med_sy = float(np.median([m["sy"] for m in container_dets if m["frame"] == cf["frame"]] or [0.389]))
                    container["pos"] = [cx, cy, 0.0]
                    container["size"] = [min(0.40, max(0.18, med_sx)), min(0.44, max(0.18, med_sy)), 0.10]
                    used_dets.append({"name": "white_basket", "bbox": cf["bbox"], "pos": [cx, cy], "color": "white"})

            # description-based global shift tweak
            dx, dy = _global_shift_from_description(description)
            if dx or dy:
                for b in blocks_found:
                    b["pos"][0] = max(-0.42, min(0.34, b["pos"][0] + dx))
                    b["pos"][1] = max(-0.22, min(0.22, b["pos"][1] + dy))
                container["pos"][0] = max(-0.30, min(0.30, container["pos"][0] + dx))
                container["pos"][1] = max(-0.18, min(0.18, container["pos"][1] + dy))

            objects = list(blocks_found)
            if not any(o["name"] == "yellow_block" for o in objects):
                objects.insert(0, _block_entry(
                    "yellow_block", "黄积木(训练占位)", DEFAULT_BLOCKS[0]["pos"],
                    DEFAULT_BLOCKS[0]["size"], DEFAULT_BLOCKS[0]["rgba"], "default",
                ))
            objects.append(container)

            method = calib_info["method"]
            if motion_stats.get("used"):
                method += f"；运动前景过滤（保留运动关联色块 {motion_stats['kept']} 处，排除静态干扰 {motion_stats['skipped']} 处）"
            if not blocks_found:
                method += "；未检测到明显色块，保留默认黄色积木占位"
            ref_idx = 0
            ref_frame = frames[ref_idx][1]
            rh, rw = ref_frame.shape[:2]
            ref_cal = calib_frames[ref_idx]
            ref_used = []
            _col_n = {}
            for _b in detect_color_blobs(ref_frame):
                if _b["u"] < 0.08 * rw or _b["u"] > 0.92 * rw or _b["v"] < 0.08 * rh or _b["v"] > 0.92 * rh:
                    continue
                _wx, _wy = map_pixel(_b["u"], _b["v"], rw, rh, ref_cal)
                _bx0, _by0, _bw0, _bh0 = _b["bbox"]
                _wxr, _ = map_pixel(_bx0 + _bw0, _by0 + _bh0 * 0.5, rw, rh, ref_cal)
                _, _wyb = map_pixel(_bx0 + _bw0 * 0.5, _by0 + _bh0, rw, rh, ref_cal)
                _pw, _ph = abs(float(_wxr - _wx)), abs(float(_wyb - _wy))
                if _pw < 0.018 or _ph < 0.018 or _pw > 0.14 or _ph > 0.14 or max(_pw, _ph) / max(1e-4, min(_pw, _ph)) > 3.2:
                    continue
                _ck = _b["color"]
                _col_n[_ck] = _col_n.get(_ck, 0) + 1
                _nm = (COLOR_BY_KEY[_ck]["body"] if _ck in COLOR_BY_KEY else _ck)
                if _col_n[_ck] > 1:
                    _nm = f"{_nm}_{_col_n[_ck]}"
                ref_used.append({"name": _nm, "bbox": _b["bbox"], "pos": [_wx, _wy]})
            _cd = detect_container(ref_frame)
            if _cd is not None:
                _wx, _wy = map_pixel(_cd["u"], _cd["v"], rw, rh, ref_cal)
                ref_used.append({"name": "white_basket", "bbox": _cd["bbox"], "pos": [_wx, _wy]})
            ref_used.sort(key=lambda d: d["bbox"][2] * d["bbox"][3], reverse=True)
            overlay_img = self._draw_detection_overlay(ref_frame, ref_used[:6], calib_info)
            internal["overlay_mode"] = "image"
            stats = {
                "frames": n_frames,
                "objects_found": len(blocks_found),
                "calibrated": bool(calib_info["calibrated"]),
                "method": method,
            }
        else:
            stage(45, "无上传图像，按自然语言描述生成场景")
            objects, notes = parse_text_scene(description, objects_json)
            internal["overlay_mode"] = "schematic"
            internal["source"] = notes.get("source", "text")
            stats = {
                "frames": 0,
                "objects_found": len([o for o in objects if o.get("role") != "container"]),
                "calibrated": False,
                "method": f"自然语言布局解析（来源：{notes.get('source', 'text')}）",
            }
            (pdir / "calibration.json").write_text(json.dumps({
                "calibrated": False, "method": "text_only",
                "note": "本次场景由自然语言/objects_json 生成，未使用视觉标定。",
            }, ensure_ascii=False, indent=2), encoding="utf-8")

        objects = self._apply_primitive_type(objects, prim_type)
        objects, llm_stats = self._apply_llm_modeling(
            pid, pdir, objects, frames, calib_frames, description, mopts, stage,
        )
        if mopts.get("model_engine") != "cv_color" or llm_stats.get("status") != "disabled":
            method_parts = [stats.get("method") or "", llm_stats.get("method_note") or ""]
            stats["method"] = "；".join(x for x in method_parts if x)
        stats["motion"] = motion_stats
        stats["model_engine"] = model_engine
        stats["effective_engine"] = llm_stats.get("effective_engine") or model_engine
        stats["primitive_type"] = prim_type
        stats["calibration_mode"] = calib_mode
        stats["modeling_llm"] = llm_stats
        with self._lock:
            if pid in self._projects:
                self._projects[pid]["modeling_config"] = mopts

        # 3) build MJCF + validate + render
        stage(65, "构建 MJCF 并校验 MuJoCo 物理模型")
        xml_text = build_scene_xml(objects)
        xml_path = pdir / "scene.xml"
        xml_path.write_text(xml_text, encoding="utf-8")
        try:
            mujoco.MjModel.from_xml_path(str(xml_path))
        except Exception as e:
            raise ValueError(f"生成的 MJCF 无法被 MuJoCo 加载：{str(e)[:300]}")

        stage(78, "渲染透视/顶视预览与检测叠加图")
        self._render_previews(xml_path, pdir)
        if overlay_img is None:
            overlay_img = self._draw_schematic(objects, bases, title=f"{pid} layout")
        (pdir / "preview_overlay.jpg").write_bytes(_encode_jpeg(overlay_img))

        stage(90, "导出 USD 与场景元数据")
        (pdir / "scene.usda").write_text(build_usda(objects, bases), encoding="utf-8")
        self._internal[pid]["objects"] = objects
        return {"objects": objects, "stats": stats, "bases": bases, "stage_text": "建模完成，场景已通过 MuJoCo 加载校验"}

    @staticmethod
    def _apply_primitive_type(objects: list[dict[str, Any]], prim_type: str) -> list[dict[str, Any]]:
        out = []
        for o in objects:
            e = copy.deepcopy(o)
            if e.get("role") != "container":
                if prim_type == "cylinder":
                    e["shape"] = "cylinder"
                    diam = max(float(e["size"][0]), float(e["size"][1]))
                    e["size"] = [round(diam, 4), round(diam, 4), e["size"][2]]
                else:
                    e["shape"] = "box"
            out.append(e)
        return out

    def _apply_llm_modeling(self, pid: str, pdir: Path, objects: list[dict[str, Any]],
                           frames: list[tuple[str, np.ndarray]], calib_frames: list[Any],
                           description: str, mopts: dict[str, Any], stage) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        engine = mopts.get("model_engine", "cv_color")
        llm_pid = str(mopts.get("llm_profile_id") or "")
        llm_info: dict[str, Any] = {
            "profile_id": llm_pid, "status": "disabled", "effective_engine": engine,
            "method_note": "", "llm_used": False,
        }
        if engine == "cv_color" and not llm_pid:
            return objects, llm_info
        if engine == "cv_motion":
            llm_info["method_note"] = f"运动前景模型（建模 LLM {llm_pid} 可用于自然语言场景对话，不改变纯视觉默认管线）"
            llm_info["effective_engine"] = "cv_motion"
            return objects, llm_info
        if engine == "cv_color":
            llm_info["status"] = "not_needed_for_cv_color"
            llm_info["method_note"] = "使用纯经典视觉建模引擎（未调用 LLM）"
            return objects, llm_info
        if self.agent is None:
            llm_info.update({"status": "fallback_cv", "fallback_reason": "Agent LLM 服务未挂载", "effective_engine": "cv_color"})
            return objects, llm_info

        t0 = time.time()
        vision_capable = self.agent.profile_supports_vision(llm_pid) if hasattr(self.agent, "profile_supports_vision") else False
        desc_txt = (description or "").strip() or "桌面上的积木与容器场景"

        # ---------- 1) VLM visual grounding when vision-capable and images available ----------
        if engine == "vlm_assisted" and frames and vision_capable:
            stage(52, f"VLM 视觉辅助建模：调用 {llm_pid} 识别物体框与语义")
            imgs_b64: list[str] = []
            n_take = min(len(frames), int(mopts.get("vlm_max_frames") or 2))
            for _, fr in frames[:n_take]:
                hh, ww = fr.shape[:2]
                sc = min(1.0, 640.0 / max(1, max(hh, ww)))
                small = cv2.resize(fr, (int(ww * sc), int(hh * sc))) if sc < 1.0 else fr
                ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
                if ok:
                    imgs_b64.append("data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii"))
            prompt = (
                "你是机器人桌面场景建模专家。观察桌面图像，结合用户描述，识别桌面上的物体。"
                '只输出 JSON：{"objects": [{"label": "中文名", "color": "yellow|orange|red|green|blue|purple", '
                '"bbox_norm": [x1,y1,x2,y2], "size_cm": 5.0, "is_container": false}]}（bbox_norm 为 0 到 1 归一化像素坐标）。'
                "最多列 6 个主要物体，bbox_norm 必须基于图像实际位置估计。\n用户描述：" + desc_txt
            )
            try:
                resp = self.agent.complete_multimodal(prompt, images_b64=imgs_b64, scope="modeling",
                                                     profile_id=llm_pid, timeout=50.0, max_tokens=1200)
                txt = resp.get("text") or ""
                m = re.search(r"\{[\s\S]*\}", txt)
                objs_raw = None
                if resp.get("ok") and m:
                    try:
                        parsed = json.loads(m.group(0))
                        if isinstance(parsed, dict) and isinstance(parsed.get("objects"), list):
                            objs_raw = parsed["objects"]
                    except Exception:
                        objs_raw = None
                if objs_raw:
                    new_objs: list[dict[str, Any]] = []
                    ref = frames[0][1]
                    rh, rw = ref.shape[:2]
                    cal0 = calib_frames[0] if calib_frames else None
                    used_n: set[str] = set()
                    cont_found = None
                    for item in objs_raw[:6]:
                        if not isinstance(item, dict):
                            continue
                        bn = item.get("bbox_norm")
                        ck = str(item.get("color") or "blue")
                        cdef = COLOR_BY_KEY.get(ck, COLOR_BY_KEY["blue"])
                        is_c = bool(item.get("is_container"))
                        if isinstance(bn, list) and len(bn) == 4 and all(isinstance(v, (int, float)) for v in bn):
                            x1, y1, x2, y2 = [max(0.0, min(1.0, float(v))) for v in bn]
                            u = (x1 + x2) * 0.5 * rw
                            v = (y1 + y2) * 0.5 * rh
                            wx, wy = map_pixel(u, v, rw, rh, cal0)
                            pw = abs((x2 - x1) * IMAGE_FOV_WIDTH_M)
                            ph = abs((y2 - y1) * IMAGE_FOV_HEIGHT_M)
                            sx = round(min(0.40 if is_c else 0.12, max(0.03, pw)), 4)
                            sy = round(min(0.44 if is_c else 0.12, max(0.03, ph)), 4)
                        else:
                            continue
                        label = str(item.get("label") or cdef["zh"] + ("容器" if is_c else "积木"))[:40]
                        if is_c:
                            cont_found = {
                                "name": "white_basket", "label": label, "pos": [max(-0.3, min(0.3, wx)), max(-0.2, min(0.2, wy)), 0.0],
                                "size": [max(0.18, sx), max(0.18, sy), 0.10], "rgba": [0.90, 0.90, 0.90, 1.0],
                                "role": "container", "source": "vlm",
                            }
                        else:
                            sz = round(min(0.12, max(0.025, float(item.get("size_cm") or 5.0) / 100.0)), 4)
                            nm = _ensure_unique(cdef["body"], used_n)
                            if nm == "orange_block" and not any(o["name"] == "yellow_block" for o in new_objs):
                                pass
                            e = _block_entry(nm, label, [max(-0.42, min(0.34, wx)), max(-0.22, min(0.22, wy)), sz / 2.0],
                                             [sx, sy, sz], cdef["rgba"], "vlm")
                            new_objs.append(e)
                    if new_objs:
                        if cont_found is not None:
                            container_out = cont_found
                        else:
                            container_out = next((o for o in objects if o.get("role") == "container"), copy.deepcopy(DEFAULT_BASKET))
                            container_out = {**container_out, "name": "white_basket", "role": "container"}
                        if not any(o["name"] == "yellow_block" for o in new_objs):
                            new_objs.insert(0, _block_entry("yellow_block", "黄积木(训练占位)", DEFAULT_BLOCKS[0]["pos"],
                                                           DEFAULT_BLOCKS[0]["size"], DEFAULT_BLOCKS[0]["rgba"], "default"))
                        final_objs = new_objs + [container_out]
                        llm_info.update({
                            "status": "ok_vlm_boxes", "llm_used": True, "vision_used": True,
                            "model": resp.get("model") or llm_pid, "latency_s": round(time.time() - t0, 2),
                            "effective_engine": "vlm_assisted",
                            "method_note": f"VLM 视觉检测（{llm_pid}）识别 {len(new_objs)} 个目标物体",
                        })
                        return final_objs, llm_info
                llm_info["vlm_fallback_reason"] = (resp.get("error") or "VLM 未返回有效 bbox JSON")[:200]
            except Exception as e:
                llm_info["vlm_fallback_reason"] = str(e)[:200]
            llm_info["method_note"] = "VLM 未返回可用视觉框，已降级为 CV 坐标 + LLM 文本语义校正（"

        # ---------- 2) LLM scene parsing / text semantic refinement ----------
        stage(54, f"建模 LLM 语义处理：调用 {llm_pid} 理解场景描述与校正物体语义")
        if engine == "llm_scene" and not frames:
            llm_info["effective_engine"] = "llm_scene"
        elif not frames:
            llm_info["effective_engine"] = "llm_scene"
        else:
            llm_info["effective_engine"] = "llm_scene_refine" if engine == "llm_scene" else "cv_plus_llm_refine"

        det_summary = [
            {"name": o.get("name"), "label": o.get("label"), "pos": [round(o["pos"][0], 3), round(o["pos"][1], 3)],
             "size_cm": round(float(o["size"][0]) * 100, 1), "container": o.get("role") == "container"}
            for o in objects
        ]
        prompt2 = (
            "你是机器人仿真场景建模助手。请结合用户的自然语言场景描述，对建模物体清单做语义标注与合理补全。\n"
            f"用户场景描述：{desc_txt}\n"
            f"视觉/默认检测到的候选物体（桌面 x 向右、y 向上，单位米）：{json.dumps(det_summary, ensure_ascii=False)}\n"
            "规则：1) 若用户明确描述某位置有物体而候选清单缺失（或用户完全在文字描述布局），输出完整的物体列表 objects："
            "每项 {name_en(英文snake_case如red_block), label(中文标签), color(yellow/orange/red/green/blue/purple), "
            "pos_m:[x, y], size_cm: 边长厘米数, is_container: 布尔值}，坐标限制在 x∈[-0.38,0.30], y∈[-0.20,0.20]。\n"
            "2) 若用户只是补充说明、未否定视觉检测结果，保留视觉实测坐标（仅在 pos_m 与原检测接近时微调），修正 label 中文命名即可。\n"
            '只输出 JSON：{"objects": [...]}。'
        )
        try:
            resp = self.agent.complete_text(prompt2, scope="modeling", profile_id=llm_pid, timeout=40.0, max_tokens=1200)
            txt = resp.get("text") or ""
            m = re.search(r"\{[\s\S]*\}", txt)
            parsed_list = None
            if resp.get("ok") and m:
                try:
                    obj = json.loads(m.group(0))
                    if isinstance(obj, dict) and isinstance(obj.get("objects"), list):
                        parsed_list = obj["objects"]
                except Exception:
                    parsed_list = None
            if parsed_list:
                updated: list[dict[str, Any]] = []
                by_name = {o["name"]: o for o in objects}
                used_names: set[str] = set()
                cont_out = next((copy.deepcopy(o) for o in objects if o.get("role") == "container"), None)
                for it in parsed_list[:8]:
                    if not isinstance(it, dict):
                        continue
                    ck = str(it.get("color") or "")
                    cdef = COLOR_BY_KEY.get(ck)
                    is_c = bool(it.get("is_container"))
                    label = str(it.get("label") or (cdef["zh"] + "积木" if cdef else "物体"))[:40]
                    sz_cm = float(it.get("size_cm") or 5.0) if isinstance(it.get("size_cm"), (int, float)) else 5.0
                    sz = round(min(12.0, max(2.0, sz_cm)) / 100.0, 4)
                    pm = it.get("pos_m")
                    pos_xy = None
                    if isinstance(pm, list) and len(pm) == 2 and all(isinstance(v, (int, float)) for v in pm):
                        px = max(-0.38, min(0.30, float(pm[0])))
                        py = max(-0.20, min(0.20, float(pm[1])))
                        pos_xy = (px, py)
                    if is_c:
                        if cont_out is None:
                            cont_out = copy.deepcopy(DEFAULT_BASKET)
                        cont_out = {**cont_out, "name": "white_basket", "role": "container", "label": label}
                        if pos_xy:
                            cont_out["pos"] = [pos_xy[0], pos_xy[1], 0.0]
                        continue
                    matched = None
                    en_name = _sanitize_name(str(it.get("name_en") or (cdef["body"] if cdef else "block")), "block")
                    if en_name in by_name:
                        matched = by_name[en_name]
                    elif cdef:
                        matched = next((o for o in objects if o.get("name", "").startswith(cdef["body"]) and o not in updated), None)
                    rgba = cdef["rgba"] if cdef else [matched["rgba"] if matched else [0.5, 0.5, 0.5, 1.0]][0]
                    base_name = (cdef["body"] if cdef else en_name)
                    nm = matched["name"] if matched and matched["name"] not in used_names else _ensure_unique(base_name, used_names)
                    used_names.add(nm)
                    if pos_xy is not None:
                        # If matched by CV and pos_hint is wildly far (>15cm away) without explicit user coordinates, keep CV
                        px, py = pos_xy
                        if matched and math.hypot(px - matched["pos"][0], py - matched["pos"][1]) > 0.18 and not description:
                            px, py = matched["pos"][0], matched["pos"][1]
                    elif matched:
                        px, py = matched["pos"][0], matched["pos"][1]
                    else:
                        continue
                    e = _block_entry(nm, label, [px, py, sz / 2.0], [sz, sz, sz], rgba, "llm_scene" if not matched else "cv_llm_refined")
                    updated.append(e)
                if updated:
                    kept_cv = 0
                    if frames:
                        used_ids = {id(by_name.get(o["name"])) for o in updated if o["name"] in by_name}
                        updated_names = {o["name"] for o in updated}
                        updated_pos = [o["pos"] for o in updated]
                        for cv_o in objects:
                            if cv_o.get("role") == "container":
                                continue
                            if cv_o["name"] in updated_names or id(cv_o) in used_ids:
                                continue
                            if any(math.hypot(cv_o["pos"][0] - p[0], cv_o["pos"][1] - p[1]) < 0.03 for p in updated_pos):
                                continue
                            cp = copy.deepcopy(cv_o)
                            cp["name"] = _ensure_unique(cp["name"], used_names)
                            used_names.add(cp["name"])
                            updated.append(cp)
                            kept_cv += 1
                    objects = self._apply_primitive_type(updated + [cont_out or copy.deepcopy(DEFAULT_BASKET)], mopts.get("primitive_type", "auto"))
                    llm_info.update({
                        "status": "ok_llm_scene", "llm_used": True, "vision_used": False,
                        "model": resp.get("model") or llm_pid, "latency_s": round(time.time() - t0, 2),
                        "method_note": (llm_info.get("method_note") or "") + f"LLM 语义建模完成（{llm_pid}，LLM 标注 {len(updated) - kept_cv} 个物体"
                                        + (f"，另保留 {kept_cv} 个视觉检测候选）" if kept_cv else "）"),
                    })
                    return objects, llm_info
            llm_info["fallback_reason"] = (resp.get("error") or "LLM 未返回有效 objects JSON")[:200]
        except Exception as e:
            llm_info["fallback_reason"] = str(e)[:200]

        llm_info["status"] = "fallback_cv"
        llm_info["latency_s"] = round(time.time() - t0, 2)
        llm_info["effective_engine"] = "cv_color" if frames else "text_rule_parser"
        llm_info["method_note"] = (llm_info.get("method_note") or "") + f"建模 LLM 调用回退（原因：{llm_info.get('fallback_reason', '')[:80]}），已保留可用视觉/规则结果）"
        return objects, llm_info

    def _extract_video_frames(self, video_path: Path, uploads: Path) -> list[Path]:
        stem = _sanitize_name(video_path.stem, "video")
        best: list[Path] = []
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg = None
        if ffmpeg:
            for fps in ("1/2", "1"):
                for old in uploads.glob(f"frame_{stem}_*.jpg"):
                    old.unlink()
                out_pat = str(uploads / f"frame_{stem}_%03d.jpg")
                cmd = [ffmpeg, "-y", "-i", str(video_path), "-vf", f"fps={fps}", "-frames:v", "16", "-q:v", "2", out_pat]
                try:
                    subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                except Exception:
                    continue
                frames = sorted(uploads.glob(f"frame_{stem}_*.jpg"))
                if len(frames) > len(best):
                    best = frames
                if len(best) >= 4:
                    break
        if not best:
            # OpenCV fallback
            cap = cv2.VideoCapture(str(video_path))
            idx = 0
            step = 1
            while len(best) < 12:
                ok, frame = cap.read()
                if not ok:
                    break
                if idx % step == 0:
                    out = uploads / f"frame_{stem}_{len(best) + 1:03d}.jpg"
                    out.write_bytes(_encode_jpeg(frame))
                    best.append(out)
                idx += 1
            cap.release()
        return best

    # ----------------------------------------------------------- modify layout
    def update_objects(self, pid: str, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if pid not in self._projects:
                raise KeyError(f"场景项目不存在: {pid}")
            proj = self._projects[pid]
            objects: list[dict[str, Any]] = copy.deepcopy(proj.get("objects") or [])
            container = next((o for o in objects if o.get("role") == "container" or o.get("name") == "white_basket"), None)
            blocks = [o for o in objects if o is not container]
            container_pos = body.get("container_pos")
            update_ops = list(body.get("update") or [])
            add_ops = list(body.get("add") or [])
            remove_ops = list(body.get("remove") or [])
            instruction = body.get("instruction") or ""
            if instruction and not (update_ops or add_ops or remove_ops or container_pos is not None):
                parsed = parse_instruction_ops(instruction, objects)
                update_ops = parsed.get("update") or []
                add_ops = parsed.get("add") or []
                remove_ops = parsed.get("remove") or []
                container_pos = parsed.get("container_pos")
                if not (update_ops or add_ops or container_pos is not None):
                    raise ValueError("无法从指令中解析出物体修改操作，请使用 update/add/remove/container_pos 或更明确的描述")
            used = {o["name"] for o in blocks}
            for op in update_ops:
                if not isinstance(op, dict):
                    continue
                name = op.get("name")
                target = next((o for o in blocks if o["name"] == name), None)
                if target is None and name == "white_basket":
                    target = container
                if target is None:
                    continue
                if "pos" in op and op["pos"] is not None:
                    pos = op["pos"]
                    cur = [float(v) for v in target.get("pos", [0, 0, 0])]
                    try:
                        x = float(pos[0])
                        y = float(pos[1])
                        if len(pos) > 2 and pos[2] is not None:
                            z = float(pos[2])
                        else:
                            z = cur[2] if len(cur) > 2 else 0.0
                        if target is not container:
                            size = target.get("size") or BLOCK_DEFAULT_SIZE
                            z = max(float(size[2]) / 2.0, min(0.35, z))
                        else:
                            z = 0.0
                        target["pos"] = [x, y, z]
                    except Exception:
                        continue
                if "size" in op and op["size"] and target is not container:
                    try:
                        target["size"] = [max(0.01, float(op["size"][0])), max(0.01, float(op["size"][1])), max(0.01, float(op["size"][2]))]
                        target["pos"][2] = max(target["pos"][2], target["size"][2] / 2.0)
                    except Exception:
                        pass
                if "rgba" in op and op["rgba"]:
                    try:
                        rgba = [float(v) for v in op["rgba"]][:4]
                        while len(rgba) < 4:
                            rgba.append(1.0)
                        target["rgba"] = rgba
                    except Exception:
                        pass
                if "label" in op and op["label"]:
                    target["label"] = str(op["label"])
            for name in remove_ops:
                blocks = [o for o in blocks if o["name"] != name]
                used.discard(name)
            for op in add_ops:
                if not isinstance(op, dict):
                    continue
                raw_name = op.get("name")
                color = _find_color_word(str(raw_name or op.get("label") or "")) or "blue"
                default_name = f"{color}_block"
                nm = _sanitize_name(raw_name, default_name) if raw_name else default_name
                nm = _ensure_unique(nm, used)
                is_box = "box" in nm.lower() or any(w in str(op.get("label") or "") for w in BOX_WORDS)
                size = op.get("size") or (BOX_DEFAULT_SIZE if is_box else BLOCK_DEFAULT_SIZE)
                try:
                    size = [max(0.01, float(size[0])), max(0.01, float(size[1])), max(0.01, float(size[2]))]
                except Exception:
                    size = list(BOX_DEFAULT_SIZE if is_box else BLOCK_DEFAULT_SIZE)
                pos = op.get("pos") or [-0.15, 0.0, size[2] / 2.0]
                try:
                    pos = [float(pos[0]), float(pos[1]), float(pos[2]) if len(pos) > 2 else size[2] / 2.0]
                except Exception:
                    pos = [-0.15, 0.0, size[2] / 2.0]
                pos[2] = max(size[2] / 2.0, min(0.35, pos[2]))
                rgba = op.get("rgba") or _norm_color_rgba(color)
                try:
                    rgba = [float(v) for v in rgba][:4]
                    while len(rgba) < 4:
                        rgba.append(1.0)
                except Exception:
                    rgba = _norm_color_rgba(color)
                blocks.append(_block_entry(nm, op.get("label") or nm, pos, size, rgba, "manual"))
            if container_pos is not None and container is not None:
                try:
                    container["pos"] = [float(container_pos[0]), float(container_pos[1]), 0.0]
                except Exception:
                    pass
            if container is None:
                container = {"name": "white_basket", "label": "白色篮子", "pos": list(DEFAULT_BASKET["pos"]),
                             "size": list(DEFAULT_BASKET["size"]), "rgba": list(DEFAULT_BASKET["rgba"]), "role": "container"}
            if not any(o["name"] == "yellow_block" for o in blocks):
                blocks.insert(0, _block_entry("yellow_block", "黄积木", DEFAULT_BLOCKS[0]["pos"], DEFAULT_BLOCKS[0]["size"], DEFAULT_BLOCKS[0]["rgba"], "default"))
            new_objects = blocks + [container]

            # rebuild + validate + render
            pdir = self._project_dir(pid)
            xml_text = build_scene_xml(new_objects)
            xml_path = pdir / "scene.xml"
            tmp_xml = pdir / "scene.xml.tmp"
            tmp_xml.write_text(xml_text, encoding="utf-8")
            try:
                mujoco.MjModel.from_xml_path(str(tmp_xml))
            except Exception as e:
                tmp_xml.unlink(missing_ok=True)
                raise ValueError(f"修改后的 MJCF 无法被 MuJoCo 加载：{str(e)[:300]}")
            tmp_xml.replace(xml_path)
            self._render_previews(xml_path, pdir)
            internal = self._internal.get(pid, {})
            if internal.get("overlay_mode") != "image":
                (pdir / "preview_overlay.jpg").write_bytes(_encode_jpeg(self._draw_schematic(new_objects, proj.get("bases"), title=f"{pid} layout")))
            (pdir / "scene.usda").write_text(build_usda(new_objects, proj.get("bases")), encoding="utf-8")
            proj["objects"] = new_objects
            proj["stats"] = dict(proj.get("stats") or {})
            proj["stats"]["objects_found"] = len([o for o in new_objects if o.get("role") != "container"])
            proj["stage_text"] = "已通过 API 修改物体布局并重新渲染"
            self._save_project(pid)
            return self._public(pid)

    # -------------------------------------------------------------- file/zip
    def _file_map(self, pid: str) -> dict[str, tuple[str, str]]:
        return {
            "persp": ("preview_persp.jpg", "image/jpeg"),
            "top": ("preview_top.jpg", "image/jpeg"),
            "overlay": ("preview_overlay.jpg", "image/jpeg"),
            "xml": ("scene.xml", "application/xml"),
            "usd": ("scene.usda", "text/plain; charset=utf-8"),
            "usda": ("scene.usda", "text/plain; charset=utf-8"),
            "json": ("scene.json", "application/json"),
        }

    def get_file(self, pid: str, kind: str) -> tuple[Path, str, str]:
        with self._lock:
            if pid not in self._projects:
                raise KeyError(f"场景项目不存在: {pid}")
            mapping = self._file_map(pid)
            if kind not in mapping:
                raise KeyError(f"未知文件类型: {kind}")
            fname, media = mapping[kind]
            path = self._project_dir(pid) / fname
            if not path.exists():
                if kind in ("persp", "top"):
                    xml_path = self._project_dir(pid) / "scene.xml"
                    self._render_previews(xml_path, self._project_dir(pid))
                elif kind in ("usd", "usda"):
                    path.write_text(build_usda(self._projects[pid].get("objects") or [], self._projects[pid].get("bases")), encoding="utf-8")
                elif kind == "json":
                    self._save_project(pid)
                    path = self._project_dir(pid) / "scene.json"
            return path, media, fname

    def _readme_text(self, pid: str) -> str:
        proj = self._projects[pid]
        lines = [
            f"# R2S2R Studio 场景包 · {proj.get('name')}",
            "",
            f"- 项目 ID: `{pid}`",
            f"- 描述: {proj.get('description') or '(无)'}",
            f"- 建模方法: {proj.get('stats', {}).get('method')}",
            f"- 是否标定: {proj.get('stats', {}).get('calibrated')}",
            f"- 帧数: {proj.get('stats', {}).get('frames')}",
            "",
            "## 目录结构",
            "- `scene.xml`: MuJoCo MJCF 场景（`<compiler meshdir=\"meshes\">`，自包含）",
            "- `meshes/*.STL`: 双臂 PiPER 网格文件",
            "- `scene.usda`: 近似 USD 布局（米制，Z 轴向上，方块用 Cube 近似，篮子用 5 个 Cube 近似，机械臂基座仅位置示意）",
            "- `scene.json`: 布局 JSON（物体名、米制位姿、尺寸、颜色）",
            "- `preview_persp.jpg` / `preview_top.jpg`: MuJoCo 真实渲染预览",
            "- `preview_overlay.jpg`: 原图检测框叠加图（或文本场景的俯视示意图）",
            "",
            "## 物体列表",
        ]
        for o in proj.get("objects") or []:
            pos = o.get("pos") or [0, 0, 0]
            size = o.get("size") or [0, 0, 0]
            lines.append(f"- `{o.get('name')}` ({o.get('label')}): pos=({pos[0]:.4f}, {pos[1]:.4f}, {pos[2]:.4f}) m, size=({size[0]:.4f}, {size[1]:.4f}, {size[2]:.4f}) m")
        lines += [
            "",
            "## 使用说明",
            "```python",
            "import mujoco",
            "m = mujoco.MjModel.from_xml_path('scene.xml')",
            "d = mujoco.MjData(m)",
            "```",
            "需要 `mujoco>=3.2` 与 `numpy<2.4`（见 requirements-sim.txt）。",
            "",
        ]
        return "\n".join(lines)

    def export_zip_bytes(self, pid: str) -> bytes:
        with self._lock:
            if pid not in self._projects:
                raise KeyError(f"场景项目不存在: {pid}")
            pdir = self._project_dir(pid)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.write(pdir / "scene.xml", "scene.xml")
                meshes_src = pdir / "meshes" if (pdir / "meshes").exists() else MESHES_DIR
                xml_text = (pdir / "scene.xml").read_text(encoding="utf-8")
                for mesh_name in referenced_meshes(xml_text):
                    src = meshes_src / mesh_name
                    if not src.exists():
                        src = MESHES_DIR / mesh_name
                    if src.exists():
                        zf.write(src, f"meshes/{mesh_name}")
                if (pdir / "scene.usda").exists():
                    zf.write(pdir / "scene.usda", "scene.usda")
                self._save_project(pid)
                zf.write(pdir / "scene.json", "scene.json")
                for fname in ("preview_persp.jpg", "preview_top.jpg", "preview_overlay.jpg"):
                    if (pdir / fname).exists():
                        zf.write(pdir / fname, fname)
                if (pdir / "calibration.json").exists():
                    zf.write(pdir / "calibration.json", "calibration.json")
                zf.writestr("README.md", self._readme_text(pid).encode("utf-8"))
            return buf.getvalue()

    # ------------------------------------------------- training scene resolver
    def scene_xml_path(self, scene_id: str | None) -> Path:
        if scene_id and scene_id in self._projects:
            p = self._project_dir(scene_id) / "scene.xml"
            if p.exists():
                return p
        return TEMPLATE_XML

    def resolve_scene_for_training(self, scene_id: str | None) -> tuple[Path, str | None]:
        """Return an xml path that has yellow_block & white_basket bodies, plus a
        fallback note when the requested project cannot be used."""
        note = None
        candidate: Path | None = None
        if scene_id and scene_id in self._projects:
            p = self._project_dir(scene_id) / "scene.xml"
            if p.exists():
                candidate = p
            else:
                note = f"场景 {scene_id} 缺少 scene.xml，回退默认模板"
        elif scene_id and scene_id != "default_lab_twin":
            note = f"未知场景 {scene_id}，回退默认模板"
        if candidate is not None:
            try:
                m = mujoco.MjModel.from_xml_path(str(candidate))
                if (mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "yellow_block") >= 0
                        and mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "white_basket") >= 0):
                    return candidate, note
                note = f"场景 {scene_id} 缺少 yellow_block/white_basket，回退默认模板"
            except Exception as e:
                note = f"场景 {scene_id} 无法被 MuJoCo 加载（{str(e)[:120]}），回退默认模板"
        return TEMPLATE_XML, note
