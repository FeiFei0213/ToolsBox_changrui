"""CAB 现场配准变换和报警框解析。"""

import math

import cv2
import numpy as np


def finite(v):
    return type(v) in (int, float) and math.isfinite(v)


def valid_width(v):
    return finite(v) and 0 <= v < 6


def key_for(v, coords):
    a, b = (tuple(round(float(q), 4) for q in p) for p in coords)
    return (round(float(v), 6), *sorted((a, b)))


def defect_data(detail):
    g = detail.get("glue")
    if not isinstance(g, list) or len(g) != 2:
        return []
    labels, hits = g
    found = []
    for i, hit in enumerate(hits):
        if not isinstance(hit, list) or len(hit) < 3:
            continue
        bbox = hit[2]
        if len(bbox) == 4 and all(finite(t) for t in bbox) and min(bbox[2:]) > 0:
            found.append((i + 1, labels[i] if i < len(labels) else "未分类", float(hit[0]), bbox))
    return found


def extract_widths(frame, detail):
    points = {}
    for region in (frame.get("measurement") or {}).get("regions") or []:
        for s in region.get("sections") or []:
            if len(s) >= 6 and valid_width(s[0]) and all(finite(n) for n in s[2:6]):
                a, b = s[2:4], s[4:6]
                key = key_for(s[0], (a, b))
                points.setdefault(
                    key, {"mm": float(s[0]), "ends": [a, b], "regions": [], "from_alarm_summary": False}
                )
                if region.get("id") not in points[key]["regions"]:
                    points[key]["regions"].append(region.get("id"))
    no_coords = []
    for kind in ("glue_width_measurement", "fixed_glue_width"):
        alarm = detail.get(kind) or {}
        if not isinstance(alarm, dict):
            continue
        for item in (alarm.get("below") or []) + (alarm.get("above") or []):
            if not isinstance(item, list) or len(item) < 2 or not valid_width(item[0]):
                continue
            v, ends = item[:2]
            if (
                not isinstance(ends, list)
                or len(ends) != 2
                or any(not isinstance(p, list) or len(p) != 2 or not all(finite(q) for q in p) for p in ends)
            ):
                no_coords.append(v)
                continue
            key = key_for(v, ends)
            points.setdefault(key, {"mm": float(v), "ends": ends, "regions": [], "from_alarm_summary": False})
            points[key]["from_alarm_summary"] = True
    return sorted(points.values(), key=lambda p: (p["mm"], p["ends"])), no_coords


def affine_for(image, matcher):
    transform = matcher.get("transform") if isinstance(matcher, dict) else None
    if not isinstance(transform, dict) or not all(k in transform for k in ("shape", "offset", "angle")):
        return None, None
    h, w = image.shape[:2]
    height, width = map(int, transform["shape"][:2])
    if min(height, width) <= 0:
        return None, None
    offset = transform["offset"]
    m = cv2.getRotationMatrix2D((width // 2, height // 2), float(transform["angle"]), 1.0)
    m[:, 2] += m[:, :2] @ np.array(
        [offset[1] + (width - w) // 2, offset[0] + (height - h) // 2], dtype=np.float64
    )
    if matcher.get("image_direction") is False:
        m[:, 2] += m[:, 0] * (w - 1)
        m[:, 0] *= -1
    return m, (width, height)


def warp_roi(image, affine, rect):
    if image is None or affine is None:
        return None
    x, y, x2, y2 = rect
    m = affine.copy()
    m[:, 2] -= [x, y]
    return cv2.warpAffine(
        image, m, (x2 - x, y2 - y), borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255)
    )


def crop_rect(center, dimensions, span):
    w, h = dimensions
    sw, sh = min(span, w), min(span, h)
    x = max(0, min(w - sw, round(center[0]) - sw // 2))
    y = max(0, min(h - sh, round(center[1]) - sh // 2))
    return x, y, x + sw, y + sh
