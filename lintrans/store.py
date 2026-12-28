# -*- coding: utf-8 -*-
"""本地存储：历史记录与收藏。都用 jsonl，追加写，不怕崩溃丢全部。"""
import json
import time
from pathlib import Path

from .config import data_dir


def _file(name):
    return data_dir() / name


def _append(name, obj):
    try:
        with open(_file(name), "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def _read_all(name, limit=None):
    p = _file(name)
    if not p.exists():
        return []
    out = []
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    if limit:
        return out[-limit:][::-1]
    return out[::-1]


def add_history(src_text, result, src_code, dst_code, app_title=""):
    return _append("history.jsonl", {
        "ts": time.time(),
        "src": src_text,
        "dst": result.text if result else "",
        "src_code": src_code,
        "dst_code": dst_code,
        "engine": result.engine if result else "",
        "app": app_title[:80],
    })


def recent_history(n=300):
    return _read_all("history.jsonl", n)


def clear_history():
    p = _file("history.jsonl")
    try:
        if p.exists():
            p.unlink()
        return True
    except OSError:
        return False


def add_favorite(src_text, result, src_code, dst_code):
    item = {
        "ts": time.time(),
        "src": src_text,
        "dst": result.text if result else "",
        "src_code": src_code,
        "dst_code": dst_code,
    }
    if _append("favorites.jsonl", item):
        return True
    return False


def favorites(n=500):
    return _read_all("favorites.jsonl", n)


def export_csv(path):
    """导出历史为 CSV（Excel 能直接打开，带 BOM）。"""
    rows = _read_all("history.jsonl")
    try:
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write("时间,原文,译文,源语言,目标语言,引擎,来源应用\n")
            for r in rows:
                t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.get("ts", 0)))
                cells = [t, r.get("src", ""), r.get("dst", ""),
                         r.get("src_code", ""), r.get("dst_code", ""),
                         r.get("engine", ""), r.get("app", "")]
                cells = ['"%s"' % str(c).replace('"', '""').replace("\n", " ")
                         for c in cells]
                f.write(",".join(cells) + "\n")
        return True
    except OSError:
        return False
