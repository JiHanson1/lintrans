# -*- coding: utf-8 -*-
"""浮窗/工具栏共用的排版原语：DPI 缩放 + 按像素折行。

为什么单独拆一个模块
------------------
改成 Canvas 全量渲染之后，两个问题从「Tk 帮我做」变成了「我自己做」：

1. 尺寸。以前有控件，`winfo_reqwidth` 直接问出来。现在元素都是画上去的，
   逼得所有坐标都得自己算，于是 `px()` 成了两个窗口的共同地基。
2. 折行。以前 Label 有 `wraplength`，Tk 内部按像素算了。现在
   `create_text` 只有在给了 `width` 时才折行，而且它折出来的行我们无法
   预先知道有几行——排版要先知道行数才能累加高度，所以只能自己折。

`px()` 放这里而不是各写一份，是因为 DPI 必须只有一处算：两处算法一旦
不一致，工具栏和浮窗在同一块屏幕上就会一大一小。
"""
import ctypes
import tkinter as tk
# 必须显式导入：`tkinter.font` 不是 `import tkinter` 的副作用，
# 不导入的话 `tk.font.Font` 直接 AttributeError（子模块要单独加载）。
import tkinter.font as tkfont

# 缓存基准 DPI。enable_dpi_awareness() 若在导入之后才调用，
# 第一次读到的会是虚拟化后的 96，所以要能自我纠正（见 _scale）。
_BASE_DPI = 96
_cached = {"dpi": None, "scale": 1.0}


def _dpi():
    """当前窗口的 DPI。读不到就当 96。

    读数优先级（这个顺序是踩出来的，别改回去）：
      1. Tk 的 winfo_fpixels("1i")——它问的是 Tk **自己的**窗口，
         句柄一定合法，读数也一定跟着进程的 DPI 感知状态走。
      2. GetDeviceCaps(LOGPIXELSY)——按系统主屏算，多屏混用时是近似值。
      3. 96 兜底。

    为什么不能再用 GetDpiForWindow(0)：
    传 0（NULL）是**非法句柄**，返回值未定义。实测在同一台机器上
    它会先后返回 144 / 0 / 96——而 _scale() 只认「dpi 变了就重算」，
    某次读到 96 就把整张布局表按 100% 算，紧接着又跳回 144，
    同一条工具栏于是出现 267x24 和 406x35 两个尺寸（复现过）。
    GetDpiForWindow 要用**真实窗口句柄**（见 _dpi_of_hwnd）。
    """
    # 1) Tk 自己算的才是进程真实的目标 DPI
    try:
        r = tk._default_root
        if r is not None:
            v = r.winfo_fpixels("1i")
            if v and 48 <= v <= 480:
                return int(round(v))
    except Exception:
        pass
    # 2) 系统主屏
    try:
        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        hdc = u32.GetDC(None)
        d = g32.GetDeviceCaps(hdc, 90)      # LOGPIXELSY
        u32.ReleaseDC(None, hdc)
        if d and d >= 48:
            return int(d)
    except Exception:
        pass
    return _BASE_DPI


def _dpi_of_hwnd(hwnd):
    """拿真实窗口句柄问 DPI。句柄无效时返回 0，交给调用方兜底。

    这才是 GetDpiForWindow 的正确用法——它要的是具体窗口，
    用来判断「这个窗口当前在哪块屏上」，是唯一能处理多屏异构缩放的办法。
    """
    if not hwnd:
        return 0
    try:
        d = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
        if d and d >= 48:
            return int(d)
    except Exception:
        pass
    return 0


def _scale():
    """取缩放比，并记住上次的 DPI。

    这里故意每次都读一遍 DPI 而不是导入时算死：进程的 DPI 感知
    可能在 `px()` 第一次被调用之后才设置（run.py 里 enable 得比较晚），
    设上去之后读数会从 96 跳到真实值（比如 144），此时要立刻跟上，
    否则整窗尺寸会按 100% 排，在 150% 屏上小一圈。
    读 DPI 是一次系统调用，几微秒，不值得为它做更复杂的失效逻辑。
    """
    d = _dpi()
    if d != _cached["dpi"]:
        _cached["dpi"] = d
        # 夹在 0.8~3.0：低于 0.8 的界面没法看，高于 3.0 是异常读数
        _cached["scale"] = max(0.8, min(d / float(_BASE_DPI), 3.0))
    return _cached["scale"]


def px(v):
    """逻辑像素 → 物理像素。

    调用方给的是「设计尺寸」，这里负责在 125%/150% 屏上等比放大。
    注意模块级常量（PAD、ARC 之类）会在导入时就固化，
    所以 run.py 必须**先**调 enable_dpi_awareness 再 import UI 模块。
    """
    return int(round(v * _scale()))


# ------------------------------------------------------------------ 折行

_FONT_CACHE = {}
_W_CACHE = {"": 0}
_W_LIMIT = 8000              # 单字符宽度缓存上限，防止长文本把内存吃掉


def _font_of(spec):
    """规格 tuple → tk.font.Font，带缓存。

    必须用真 Font 对象来 measure：Canvas 的 create_text 接受 tuple，
    但不提供测量接口，而折行必须知道每段到底多宽。
    缓存是因为 Font 构造要过一遍 Tk，一行字里反复构造会明显拖慢。
    """
    key = tuple(spec) if isinstance(spec, (tuple, list)) else spec
    f = _FONT_CACHE.get(key)
    if f is None:
        try:
            f = tkfont.Font(font=spec)
        except Exception:
            # 极端情况（还没建 root）退回 TkDefaultFont，尺寸会有偏差但不崩
            f = tkfont.Font()
        _FONT_CACHE[key] = f
    return f


def _measure(f, s):
    """量一段文字的像素宽，带缓存。"""
    ck = (id(f), s)
    v = _W_CACHE.get(ck)
    if v is not None:
        return v
    try:
        v = int(f.measure(s))
    except Exception:
        # Tk 挂了就按字符类型估：汉字约 2 倍宽，ASCII 约 1 倍
        v = sum(2 if ord(ch) > 127 else 1 for ch in s) * 7
    if len(_W_CACHE) < _W_LIMIT:
        _W_CACHE[ck] = v
    return v


def _tokens(line):
    """把一行切成可断行的最小单位。

    为什么不能按字符切
    ----------------
    按字符切会把英文单词拦腰截断（"transla/tion"），非常难看；
    而中文没有空格，又必须能在任意字之间断。所以分成三类：
      - ASCII 连续串（单词、数字、URL 主体）→ 整体不可断
      - 非 ASCII 单字（汉字、假名、韩文）→ 每字可断
      - 空格串 → 跟随前一段，换行时丢弃
    标点当普通字符处理，跟着当前类型走。

    URL 例外：翻译结果里链接很常见，整条当一个 token 的话，
    一旦超过行宽就只能按字符硬切，切出 "https://example.com/very/long/pa"
    + "th/that" 这种断法，读起来很别扭。所以在 URL 的天然分隔符
    （/ - ? & = .）后面额外开一个断点，让折行落在语义上合理的位置。
    """
    out = []
    buf = []
    mode = None                     # "wide" | "ascii" | "space"

    def flush():
        if buf:
            out.append("".join(buf))
            del buf[:]

    # ASCII 串里可以作为断点的字符。断点保留在前一段的末尾，
    # 这样切出来是 "…/very/" + "long/path" 而不是 "…/very" + "/long/path"。
    BREAK_AFTER = "/-?&=."

    for ch in line:
        if ch == " ":
            m = "space"
        elif ord(ch) > 127:
            m = "wide"
        else:
            m = "ascii"
        if m != mode:
            flush()
            mode = m
        buf.append(ch)
        # 断点字符紧跟的下一段另起一个 token
        if mode == "ascii" and ch in BREAK_AFTER:
            flush()
    flush()
    return out


def _hard_break(f, s, width):
    """单个 token 比整行还宽时的兜底：按字符硬切。

    只有长 URL、连续数字串会走到这里。宁可断得难看，也不能让它溢出窗口。
    """
    out = []
    cur = ""
    for ch in s:
        if cur and _measure(f, cur + ch) > width:
            out.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out or [""]


def wrap_text(text, font, width):
    """按像素宽度折行，返回行列表。

    只做折行，不做对齐和缩进——缩进交给调用方（它知道自己在画什么）。
    原有换行符一律尊重（用户粘贴的文本里可能有），空行保留一行高度。
    """
    text = text or ""
    width = int(width)
    if width <= 0:
        return [text] if text else [""]

    f = _font_of(font)
    lines = []

    for para in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not para:
            lines.append("")
            continue

        cur = ""
        cur_w = 0
        for tok in _tokens(para):
            tw = _measure(f, tok)

            # 空格不占行首：上一行已经断了的话，直接吃掉
            if not cur and tok.strip() == "":
                continue

            if cur_w + tw <= width:
                cur += tok
                cur_w += tw
                continue

            # 放不下：先把当前行收掉
            if cur.strip():
                lines.append(cur.rstrip())

            # 纯空格 token 不单独成行
            if tok.strip() == "":
                cur, cur_w = "", 0
                continue

            if tw <= width:
                cur, cur_w = tok, tw
            else:
                # 超长 token：硬切，切剩的部分继续参与后续累加
                parts = _hard_break(f, tok, width)
                lines.extend(parts[:-1])
                cur = parts[-1]
                cur_w = _measure(f, cur)

        if cur.strip() or not lines:
            lines.append(cur.rstrip())

    return lines or [""]


def text_height(lines, font, line_ratio=1.55):
    """折行结果占的高度。和 Popup._para 里的行高算法保持一致。"""
    size = 9
    try:
        size = abs(int(font[1])) if isinstance(font, (tuple, list)) else 9
    except Exception:
        pass
    return int(max(1, len(lines)) * size * line_ratio)
