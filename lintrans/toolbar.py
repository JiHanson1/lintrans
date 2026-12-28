# -*- coding: utf-8 -*-
"""划词工具栏：毛玻璃 + 动效。

划完词松手，先在选区旁边浮出一条小横条，六个动作：
翻译 / 搜索 / 复制 / 朗读 / 解释 / 截图。点其中一个才真的干活。

为什么整条工具栏是画在 Canvas 上的
--------------------------------
毛玻璃要求窗口背景是半透明位图。Tk 的 Label/Frame 一定会用不透明
色刷自己的矩形，只要放一个控件就会在玻璃上糊出一块死色，玻璃立刻破功。
所以这里不建任何子控件，六个按钮全是 Canvas item——图标、文字、hover
高亮块都直接画上去。代价是所有布局要手算，好处是整块玻璃完整连续。

玻璃怎么来的见 fx.py 顶部注释：自己 BitBlt 抓背景 + 高斯虚化。
"""
import tkinter as tk
import tkinter.font as tkfont

from . import fx
from . import theme as T
from . import win32 as W
# 从 popup_util 取 px 而不是从这个包自己的 popup 取：
# 两个模块都用同一份 DPI 换算，绕开一层依赖也避免循环导入。
# 这里连模块一起导入（别名 P），因为 refresh_metrics() 需要拿 _scale()：
# px() 每调一次都重读 DPI，逐项调会跨过 96->144 的跳变，必须先把
# 缩放比取死一次再自己换算。只 import px 的话 P 就是未定义。
from . import popup_util as P
from .popup_util import px

# 动作定义：(key, 显示名, 图标类型)
ACTIONS = (
    ("translate", "翻译", "translate"),
    ("search", "搜索", "search"),
    ("copy", "复制", "copy"),
    ("speak", "朗读", "speak"),
    ("explain", "解释", "explain"),
    ("shot", "截图", "shot"),
)

# 分组之间空一段：前四个是「看文字」，后两个是「深加工」
GROUP_BREAK = 4

# ------------------------------------------------------------------ 布局常量
# 这些**不能**写成模块级 `px(...)` 常量。
#
# 踩过的坑：`ICON = px(15)` 在 import 那一刻就求值了，而 app.py 是
# 先 import Toolbar、再在 `App.__init__` 里调 enable_dpi_awareness()。
# 于是图标读到的 scale 是 1.00（按 100% 算死 15px），之后进程变成
# 150% DPI 也不会重算；可字号是在 _measure() 运行时才调的 px()，
# 拿到的却是 150%。一静一动，图标停在 100%、文字按 150% 画，
# 比例当场失衡，而且换个缩放比的屏幕会再错一次。
#
# 所以改成「运行时刷新」：全部先置 0，由 refresh_metrics() 在
# Toolbar 构造时按当时的真实 DPI 算一遍。paint() 照旧读全局，
# 不用改签名。
ICON = 0
IW = 1
K = 1.0
PAD_X = 0              # 内容左右内边距
PAD_Y = 0              # 内容上下内边距
CELL_PAD_X = 0         # 每个按钮左右内边距
ICON_GAP = 0           # 图标与文字间距
SEP_W = 0              # 分组竖线占位宽度（含两侧留白）
ARC = 0                # 圆角半径
CELL_H = 0             # 按钮格子的高度（图标 + 上下呼吸空间）
SEP_INSET = 0          # 分组竖线离上下沿的留白
HAIR = 1               # 细边（hover 框内缩）
FONT_PX = 0            # 文字大小，单位是**像素**（见 _font_size 的注释）


def refresh_metrics():
    """按当前 DPI 重算全部布局常量。Toolbar 构造时调。

    关键：整张表只取**一次**缩放比。
    `px()` 每调一次都会重新读一遍系统 DPI，而进程刚做完 DPI 感知时
    这个读数会从 96 跳到 144。逐项调 px() 时正好跨过这次跳变，
    就会出现「图标按 100% 算 12px、间距按 150% 算 6px」的半截工具栏——
    实测过一次 370x29 和 406x35 两个尺寸，就是同一份代码量的。
    所以先把 scale 取死，后面全部用它换算。
    """
    global ICON, IW, K, PAD_X, PAD_Y, CELL_PAD_X, ICON_GAP, SEP_W, ARC
    global CELL_H, SEP_INSET, HAIR, FONT_PX
    s = P._scale()

    def q(v):
        return int(round(v * s))

    # 字号 12px 是用户 2026-12-17 拍的板：单字 12px，约为框选正文
    # （13px）的 92%，看着不再"小一圈"。图标必须跟着长，不然 12px 的
    # 字配 12px 的图标，字会比图标显眼，整条重心散掉。
    ICON = q(14)
    IW = max(1, q(1.1))
    K = ICON / 15.0
    PAD_X = q(4)
    # 上下外边距给 2 而不是 3：总高必须卡在 32（跟改前持平，用户要"搞小点"，
    # 高度反涨就说不过去）。省下来的这 2px 全部还给格子内部，
    # 让字上下各留 3px 的呼吸，而不是贴边。
    PAD_Y = q(2)
    CELL_PAD_X = q(4)
    ICON_GAP = q(4)
    SEP_W = q(7)
    ARC = q(7)
    # 格子高 = 图标 + 上下呼吸。15px 图标 + 5 = 20；
    # 但 12px 字的行高是 17，20 的格子上下各余 1.5px，太贴。
    # 所以取 max：字行高 + 4 的呼吸，保证任何 DPI 下都裁不到字。
    CELL_H = max(ICON + q(5), q(21))
    SEP_INSET = max(1, q(2))
    HAIR = max(1, q(1))
    FONT_PX = q(12)
    return s


def _font_size():
    """Tk 的 Font size 单位陷阱。

    正数按**点数**解释（1pt = dpi/72 像素），负数按**像素**解释。
    原来写的 `size=px(8.5)` 在 150% 屏上得到 13，被当成 13pt，
    实际行高 26px —— 是本意 13px 的两倍。整条工具栏"显大"就是
    这么来的，不是间距问题。

    这里返回负数，让尺寸只由 FONT_PX（物理像素）决定，
    在 100%/150%/200% 下视觉大小都一致。
    """
    return -max(9, int(FONT_PX))


def _icon_points(kind):
    """把图标拆成一组绘制指令，Canvas 和 PIL 两条路共用同一份几何。

    返回 (lines, ovals, rects, arcs, polys)，坐标是 15x15 逻辑单位。
    这样改图标只需要动这里，不用在绘制函数里重复一遍。
    """
    L, O, R, A, P = [], [], [], [], []
    if kind == "translate":                       # 文 + A
        L += [(2, 5, 8, 5), (5, 3, 5, 5), (2, 5, 6, 10),
              (9, 13, 12, 4), (12.6, 4, 13.4, 13), (10, 10, 12.8, 10)]
    elif kind == "search":                        # 放大镜
        O.append((7, 7, 4.4))
        L.append((10.4, 10.4, 13.4, 13.4))
    elif kind == "copy":                          # 两张叠纸
        R.append((1.8, 1.8, 9.8, 9.8))
        L += [(5.2, 13.2, 13.2, 13.2), (13.2, 13.2, 13.2, 5.2)]
    elif kind == "speak":                         # 喇叭 + 声波
        P.append([2, 6.2, 4.4, 6.2, 8.8, 3.2, 8.8, 11.8, 4.4, 8.8, 2, 8.8])
        A.append((7, 4.4, 13.4, 10.6, -52, 104))
    elif kind == "explain":                       # 灯泡
        O.append((7.5, 6.2, 3.9))
        L += [(5.7, 10.2, 5.7, 12.2), (9.3, 10.2, 9.3, 12.2),
              (5.4, 13.3, 9.6, 13.3)]
    elif kind == "shot":
        # 截图：虚线方框 + 四角把手。比"相框+山"更能表达"框选一块"，
        # 也不会跟"图片"混淆。四角是短折线，框线中间留空显虚。
        L += [
            # 左上角
            (2.2, 5.6, 2.2, 2.2), (2.2, 2.2, 5.6, 2.2),
            # 右上角
            (9.4, 2.2, 12.8, 2.2), (12.8, 2.2, 12.8, 5.6),
            # 左下角
            (2.2, 9.4, 2.2, 12.8), (2.2, 12.8, 5.6, 12.8),
            # 右下角
            (9.4, 12.8, 12.8, 12.8), (12.8, 12.8, 12.8, 9.4),
            # 框线中段的断线（虚框感）
            (5.4, 2.2, 6.6, 2.2), (8.4, 2.2, 9.6, 2.2),
            (5.4, 12.8, 6.6, 12.8), (8.4, 12.8, 9.6, 12.8),
            (2.2, 6.4, 2.2, 8.4), (12.8, 6.4, 12.8, 8.4),
        ]
    elif kind == "image":                         # 相框 + 山（旧生图图标，留着备用）
        R.append((1.8, 2.6, 13.2, 12.4))
        O.append((5.4, 6.1, 1.1))
        L += [(2.6, 11.4, 6.2, 8.0), (6.2, 8.0, 8.6, 9.9),
              (8.6, 9.9, 10.6, 8.3), (10.6, 8.3, 13.0, 11.2)]
    return L, O, R, A, P


def paint(cv, kind, col, ox=0, oy=0, tag=None):
    """在已存在的 Canvas 上画一个线性图标。ox/oy 是左上角偏移。"""
    L, O, R, A, P = _icon_points(kind)
    kw = {"tags": tag} if tag else {}

    def X(v):
        return ox + v * K

    def Y(v):
        return oy + v * K

    for x1, y1, x2, y2 in L:
        cv.create_line(X(x1), Y(y1), X(x2), Y(y2), fill=col, width=IW,
                       capstyle="round", **kw)
    for cx, cy, r in O:
        cv.create_oval(X(cx - r), Y(cy - r), X(cx + r), Y(cy + r),
                       outline=col, width=IW, **kw)
    for x1, y1, x2, y2 in R:
        cv.create_rectangle(X(x1), Y(y1), X(x2), Y(y2),
                            outline=col, width=IW, **kw)
    for x1, y1, x2, y2, st, ex in A:
        cv.create_arc(X(x1), Y(y1), X(x2), Y(y2), start=st, extent=ex,
                      style="arc", outline=col, width=IW, **kw)
    for pts in P:
        cv.create_polygon([X(v) if i % 2 == 0 else Y(v)
                           for i, v in enumerate(pts)],
                          outline=col, fill="", width=IW, **kw)


class Toolbar:
    """一条横向动作条。不持有业务逻辑，点了就把动作名丢给回调。"""

    def __init__(self, root, colors, cfg, on_action=None, on_close=None):
        # 必须在这里按当前真实 DPI 重算布局常量：模块级常量是在 import
        # 那一刻算的，而那时进程往往还没做 DPI 感知（见文件头的长注释）。
        # 顺手把这一次的缩放比存下来，后面定位偏移都用它，
        # 避免同一条工具栏里存在两套尺寸。
        self._scale = refresh_metrics()

        self.root = root
        self.colors = colors
        self.cfg = cfg
        self.on_action = on_action
        self.on_close = on_close

        self.visible = False
        self.text = ""
        self._anchor = (0, 0)
        self._btn = {}
        self._hover_key = None
        self._hover_p = 0.0
        self.hwnd = None
        self._glass = None          # 当前玻璃 PhotoImage，必须持有引用
        self._geom = (0, 0, 0, 0)
        self._ticker = None

        # 魔色：窗口底色 + transparentcolor 抠掉，只留玻璃图本身
        self._magic = "#02040A"

        self.top = tk.Toplevel(root)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=self._magic)
        try:
            # Vista 以上才有；抠色让卡片圆角外的像素真正透明，
            # 这样玻璃的圆角和系统阴影不会被一层方矩形框住。
            self.top.attributes("-transparentcolor", self._magic)
        except Exception:
            pass

        self.cv = tk.Canvas(self.top, bg=self._magic, bd=0,
                            highlightthickness=0, takefocus=0)
        self.cv.pack(fill="both", expand=True)

        self._build()
        self.top.bind("<Escape>", lambda e: self.hide())
        self.cv.bind("<Motion>", self._on_motion)
        self.cv.bind("<Leave>", lambda e: self._set_hover(None))
        self.cv.bind("<Button-1>", self._on_click)

    # ---------------------------------------------------------- 构建

    def _measure(self):
        """量出整条工具栏的尺寸，并记下每个按钮的矩形。

        必须手算：没有 Tk 控件就没有 winfo_reqwidth 可问。
        """
        c = self.colors
        f = tkfont.Font(family=T.FONT_UI, size=_font_size())
        # 按钮高度 = 图标 + 上下呼吸空间，统一从 CELL_H 取。
        # 窗口总高必须跟按钮矩形用「同一个数」，不能一边用 ICON、
        # 一边用 ICON+px(6)——早先就是这样把总高算少了 6px，
        # 文字下半截和按钮下沿全被窗口边缘裁掉，看着只剩上半部分。
        cell_h = CELL_H
        cw = 0
        self._geo = {}
        x = PAD_X

        for i, (key, label, icon) in enumerate(ACTIONS):
            if i == GROUP_BREAK:
                x += SEP_W
            tw = f.measure(label)
            # 左右各 CELL_PAD_X；图标与文字之间留 ICON_GAP
            w = CELL_PAD_X + ICON + ICON_GAP + tw + CELL_PAD_X
            self._geo[key] = (x, PAD_Y, w, cell_h, icon, label)
            x += w
            cw = x
        # 最后再加右边距
        total_w = cw + PAD_X
        total_h = cell_h + PAD_Y * 2
        return total_w, total_h

    def _build(self):
        """初次构建只需量尺寸；真正的绘制在 _render 里跟着玻璃一起重画。"""
        self._w, self._h = self._measure()
        self.cv.configure(width=self._w, height=self._h)

    def _render(self, w, h):
        """重画全部内容。玻璃换新之后必须整条重画——item 是画在旧图上的。

        注意 cv.delete("all") 会把玻璃图一起删掉，所以这里要从
        self._glass 缓存里把它重新贴回去，并压到最底层。
        hover 每动一次都会走这里，玻璃要是贴不回来，整条就变透明窟窿。
        """
        c = self.colors
        cv = self.cv
        cv.delete("all")
        cv.configure(width=w, height=h)

        if self._glass is not None:
            cv.create_image(0, 0, image=self._glass, anchor="nw",
                            tags=("glass",))
            cv.tag_lower("glass")

        sep = self._sep_color()
        hover_bg = self._hover_color()

        for i, (key, label, icon) in enumerate(ACTIONS):
            if key not in self._geo:
                continue
            x, y, bw, bh, icon_kind, _ = self._geo[key]

            # 分组竖线：从前一个按钮右边界往右找中点
            if i == GROUP_BREAK:
                sx = x - SEP_W / 2 + SEP_INSET
                cv.create_line(sx, PAD_Y + SEP_INSET, sx, h - PAD_Y - SEP_INSET,
                               fill=sep, width=1)

            if self._hover_key == key:
                cv.create_rectangle(
                    x + HAIR, PAD_Y, x + bw - HAIR, PAD_Y + bh,
                    fill=hover_bg, outline="", tags=("hover",))

            iy = PAD_Y + (bh - ICON) / 2
            # 未悬停时用 fg 而不是 fg_sub：玻璃底下是什么颜色无法预知，
            # fg_sub(#6B7280) 压在虚化后的草绿上实测对比度只有 3.6:1，
            # 达不到 WCAG 4.5:1。fg(#1A1D21) 在同样的底上有 8.7:1。
            # 悬停才提亮成 accent，用颜色变化而不是变淡来表示"选中"。
            col = c["accent"] if self._hover_key == key else c["fg"]
            paint(cv, icon_kind, col, x + CELL_PAD_X, iy)

            cv.create_text(x + CELL_PAD_X + ICON + ICON_GAP,
                           PAD_Y + bh / 2, text=label, anchor="w",
                           fill=col, font=(T.FONT_UI, _font_size()))

        # 悬停高亮压在图标下面，别盖住文字
        try:
            cv.tag_lower("hover")
        except Exception:
            pass

    def _sep_color(self):
        """分组线的颜色。玻璃上没有纯色可参照，按主题取个中间调。"""
        return self.colors["border"] if self.colors["name"] == "light" \
            else "#4A5160"

    def _hover_color(self):
        """悬停底色。浅色主题用浅蓝灰，深色主题用偏亮的中性色。"""
        if self.colors["name"] == "light":
            return "#D9E4F7"
        return "#39414F"

    # ---------------------------------------------------------- 交互

    def _hit(self, x, y):
        for key, (bx, by, bw, bh, _, _) in self._geo.items():
            if bx <= x <= bx + bw and by <= y <= by + bh:
                return key
        return None

    def _on_motion(self, event):
        self._set_hover(self._hit(event.x, event.y))

    def _set_hover(self, key):
        if key == self._hover_key:
            return
        self._hover_key = key
        try:
            self.cv.configure(cursor="hand2" if key else "arrow")
        except Exception:
            pass
        self._render(self._w, self._h)

    def _on_click(self, event):
        key = self._hit(event.x, event.y)
        if key:
            self._fire(key)

    def _fire(self, key):
        if self.on_action:
            self.on_action(key, self.text)

    # ---------------------------------------------------------- 显示

    def _apply_glass(self, w, h, x, y):
        """抓 (x, y) 处的屏幕背景做成玻璃，存进 self._glass。

        必须在窗口 deiconify **之前**抓，否则会把自己的窗口也拍进去。
        这里只负责生成，不负责贴——贴的动作在 _render 里统一做，
        免得两处都画一遍玻璃、还要分先后。
        """
        c = self.colors
        base = c["glass_base"]
        # __getitem__ 对不存在的键返回 None，用 float() 转换会炸，
        # 所以垫一个 or 兜底；不要用 `in self.cfg`——Config 早期缺
        # __contains__ 时那种写法会退化成长循环（已补上，但这里没必要冒险）
        strength = float(self.cfg["glass_strength"] or 0.55)
        blur = max(10, int(w / 26))          # 窄窗口用小半径，糊得更均匀
        border = self._border_color()
        # band 让玻璃的明度被约束在「深色字压得住」的区间里。
        # 不传的话默认是浅色主题那套，深色主题下白色网页会透成一片白。
        band = c.get("glass_band") or (26, 14)
        card, main = fx.glass_card(
            x, y, w, h, base, strength=strength, radius=ARC,
            blur=blur, border=border, hi=0.26, band=band)
        if card is None:
            return
        ph = fx.to_photo(card, tk)
        if ph is None:
            return
        self._glass = ph

    def _border_color(self):
        """玻璃描边：浅色主题用白（模拟高光边），深色用浅灰。"""
        return "#FFFFFF" if self.colors["name"] == "light" else "#5A6270"

    def show(self, x, y, text, near_rect=None):
        """在 (x, y) 附近弹出。near_rect 是选区的屏幕矩形 (l, t, r, b)，
        有的话优先贴在选区下方居中；没有就贴着鼠标右下。"""
        self.text = text or ""
        self._anchor = (x, y)
        self._hover_key = None

        w, h = self._w, self._h
        left, top_, right, bottom = W.work_area(x, y)
        # 定位偏移统一用构造时那一份缩放比，别在这里再读 DPI
        s = self._scale
        off8 = int(round(8 * s))
        off6 = int(round(6 * s))

        if near_rect:
            l, t, r, b = near_rect
            nx = (l + r) // 2 - w // 2
            ny = b + off8
            if ny + h > bottom - off6:           # 下面放不下就翻到选区上方
                ny = t - h - off8
        else:
            nx = x + int(round(10 * s))
            ny = y + int(round(14 * s))

        nx = max(left + off6, min(nx, right - w - off6))
        ny = max(top_ + off6, min(ny, bottom - h - off6))

        # 先抓玻璃再显示窗口，否则截到自己
        self.top.geometry("%dx%d+%d+%d" % (w, h, nx, ny))
        self.top.update_idletasks()
        self._apply_glass(w, h, nx, ny)
        self._render(w, h)

        self._geom = (nx, ny, w, h)
        self.top.geometry("%dx%d+%d+%d" % (w, h, nx, ny))
        self.top.update_idletasks()
        self.top.geometry("%dx%d+%d+%d" % (w, h, nx, ny))
        self.top.deiconify()
        self.top.lift()
        self.visible = True
        self._native(w, h)
        self._animate_in(nx, ny, w, h)

    def _native(self, w, h):
        try:
            if not self.hwnd:
                self.hwnd = W.hwnd_of_tk(self.top)
                W.set_no_activate(self.hwnd, True)
            # 玻璃自己带圆角，不要再让系统切一次——重复切会把抗锯齿边啃掉
        except Exception:
            pass

    def _animate_in(self, x, y, w, h):
        """出场：淡入 + 从下往上滑 8px。

        不做缩放：改尺寸要重新抓屏重算玻璃，成本高且会闪。
        纵向位移 + 淡入已经够"弹出来"的感觉了。
        注意 NOACTIVATE 窗口的 alpha 动画偶尔会被系统忽略，
        所以收尾强制写一次目标值。
        """
        try:
            self.top.attributes("-alpha", 0.0)
        except Exception:
            return
        if self._ticker:
            self._ticker.cancel()
        self._ticker = fx.Ticker(self.top)

        # 位移也用构造时那一份缩放比，别在这里再读一次 DPI
        dy = int(round(8 * self._scale))
        tgt = float(self.cfg["opacity"])

        def frame(p):
            try:
                self.top.attributes("-alpha", max(0.02, tgt * p))
                yy = int(round(y + dy * (1 - p)))
                self.top.geometry("%dx%d+%d+%d" % (w, h, x, yy))
            except Exception:
                pass

        def done():
            try:
                self.top.attributes("-alpha", tgt)
                self.top.geometry("%dx%d+%d+%d" % (w, h, x, y))
            except Exception:
                pass

        self._ticker.run(165, frame, on_done=done, ease=fx.ease_out_quint)

    def hide(self):
        if not self.visible:
            return
        self.visible = False
        if self._ticker:
            self._ticker.cancel()
        try:
            self.top.withdraw()
        except Exception:
            pass

    # ---------------------------------------------------------- 几何（给钩子用）

    def rects(self):
        if not self.visible:
            return []
        try:
            return [(self.top.winfo_x(), self.top.winfo_y(),
                     self.top.winfo_x() + self.top.winfo_width(),
                     self.top.winfo_y() + self.top.winfo_height())]
        except Exception:
            return []

    def restyle(self, colors):
        """主题切换：配色变了，玻璃底色也要跟着变，重画一遍即可。"""
        self.colors = colors
        self.top.configure(bg=self._magic)
        self.cv.configure(bg=self._magic)
        # 主题切换时窗口可能已被拖到另一块缩放比不同的屏上，顺手重算一次
        refresh_metrics()
        self._w, self._h = self._measure()
        if self.visible:
            x, y = self.top.winfo_x(), self.top.winfo_y()
            self._apply_glass(self._w, self._h, x, y)
        self._render(self._w, self._h)
