# -*- coding: utf-8 -*-
"""配置读写。放在 %APPDATA%\\LinTrans\\config.json，便携模式下放程序目录。"""
import json
import os
import sys
from pathlib import Path

DEFAULTS = {
    "engine": "online",            # online | offline | auto（在线失败后回落离线）
    "src_lang": "auto",
    "dst_lang": "zh-CN",
    "trigger": "select",           # select = 选中即翻 | hotkey = 快捷键呼出
    "hotkey": "alt+t",
    "auto_speak": False,           # 出译文后自动朗读
    "theme": "light",              # light | dark | system
    "font_size": 13,
    "max_chars": 3000,             # 超过则不翻，避免误选整篇文章
    "min_chars": 1,
    "first_run_done": False,
    "window_width": 360,
    "opacity": 0.98,

    # ---- 开机自启 ----
    # 这是个"随时待命"的工具：不开机起来，划词就等于没有。
    # 默认开 —— 用户装上就是要它常驻的。
    # 实现见 autostart.py：写 HKCU 的 Run 键，不需要管理员权限。
    "autostart": True,

    # ---- 工具栏 ----
    # 划选后先出工具栏，点动作才干活。关掉就退回老行为：直接出译文。
    "toolbar_enabled": True,
    "search_engine": "baidu",      # baidu | google | bing | sogou

    # ---- 截图 ----
    # 单独一个截图热键：工具栏只在"选中文字"后才弹，纯图片（网页配图、
    # 聊天里的图）根本选不出字，就没地方点「截图」了。热键是唯一能
    # 随手叫出截图遮罩的入口，与划词那条链路完全无关。
    "shot_hotkey": "alt+s",

    # ---- 划词黑名单 ----
    # 这些程序里根本没有"能选中的文字"，划一下钩子却当成选词，
    # UIA 取不到 → 退到剪贴板 → 往对方进程注入 Ctrl+C。
    # AutoCAD 的 Ctrl+C 是 COPYCLIP，命令执行中收到等于取消命令，
    # 表现就是「画线画一段就被打断」。这类程序一律不碰。
    # 填 exe 文件名（小写，带不带 .exe 都行）。
    "skip_exes": [
        # AutoCAD / 中望 / 浩辰 —— 画图类，Ctrl+C 会打断命令
        "acad.exe", "acadlt.exe", "acadiso.exe",
        "zwcad.exe", "gcad.exe",
        # 图像处理 —— 画布上的拖动是画笔，不是选字
        "photoshop.exe", "illustrator.exe", "coreldrw.exe",
        # 截图/录屏软件自己也要拖框
        "snipaste.exe", "screentogif.exe",
    ],

    # 更狠的一道闸：往当前程序发 Ctrl+C 之前，先看它有没有文本光标，
    # 没有就不发。能挡住名单里没写到的画图程序。
    # 默认关：Chrome / Edge 是自绘光标，hwndCaret 常为 0，
    # 开了这个开关网页划词会失效。名单够用就别开。
    "caret_gate": False,

    # ---- 毛玻璃 / 动效 ----
    # Tk 拿不到系统 Acrylic 真模糊（客户区被不透明底色盖死），
    # 所以改成自己截背景图做虚化。glass_strength 是往主题色上盖多少：
    # 0.35 很透（背后颜色斑驳）、0.55 磨砂、0.80 接近实色。
    "glass_enabled": True,
    "glass_strength": 0.55,
    "anim_enabled": True,          # 关掉就是以前那种瞬间出现

    # ---- 解释（OpenAI 兼容） ----
    "llm_url": "http://127.0.0.1:1234/v1",
    "llm_model": "qwen3-14b",      # 0.5b 那个小模型实测不可用
    "llm_key": "",
    "llm_timeout": 120,
}


def app_dir() -> Path:
    """程序所在目录（打包后是 exe 目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    portable = app_dir() / "portable.txt"
    if portable.exists():
        d = app_dir() / "data"
    else:
        base = os.environ.get("APPDATA") or str(Path.home())
        d = Path(base) / "LinTrans"
    d.mkdir(parents=True, exist_ok=True)
    return d


class Config:
    def __init__(self):
        self.path = data_dir() / "config.json"
        self.data = dict(DEFAULTS)
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k in DEFAULTS:
                        self.data[k] = v
        except (OSError, ValueError):
            pass

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def __contains__(self, k):
        """必须显式实现，否则 `"k" in cfg` 会死循环。

        对象没有 __contains__ 也没有 __iter__ 时，`in` 会退回序列协议，
        从 obj[0]、obj[1] 一个一个往下试直到 IndexError。而 __getitem__
        对任何键都返回 .get(k, None)、永远不抛 IndexError，于是这个探测
        永不终止——表现为整个进程卡死，没有任何报错。
        """
        return k in self.data or k in DEFAULTS

    def __getitem__(self, k):
        return self.data.get(k, DEFAULTS.get(k))

    def __setitem__(self, k, v):
        self.data[k] = v

    def update(self, **kw):
        self.data.update(kw)
        self.save()


CONFIG = Config()
