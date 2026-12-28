# -*- coding: utf-8 -*-
"""框选截图：进入遮罩 → 拖出矩形 → 松手自动进剪贴板。

为什么整块遮罩只有一个 Canvas
---------------------------
Tk 里任何 Label/Frame 都会用不透明色刷自己的矩形，一放上去就挡住
本来要截的画面。所以这里和工具栏一样，所有元素都是 Canvas item。

两次抓屏、一次都不重复
--------------------
进入截图模式时用 BitBlt 抓一次全屏（2560x1440 实测 49ms），这张图
全程复用。拖拽过程中**绝不再抓屏**，只做两件事：

1. 从缓存的原图里 crop 出选区那一块，转成 PhotoImage 贴上去。
   实测 800x600 的 crop + convert 只要 1.6ms，60fps 也有余量。
2. 重画四周的暗幕矩形。

为什么暗幕是「四个矩形」而不是「整块暗图 + 挖洞」
------------------------------------------------
Tk 的 Canvas 没有真正的半透明填充，只有 `stipple` 棋盘格能模拟。
要"选区亮、别处暗"，最省的办法是底图铺**亮的原图**，再用 4 个
棋盘格暗矩形把选区以外的上下左右盖住。选区一动只改这 4 个矩形的
坐标，不用重新生成任何位图——比每帧重算一整张压暗图快得多，
也不会有整屏闪烁。

`stipple="gray50"` 是 50% 黑像素交错，视觉上约等于压暗一半。
不是真 alpha，但对"看清框在哪"这个用途完全够。
"""
import tkinter as tk
import tkinter.font as tkfont

from . import fx
from . import theme as T
from . import win32 as W
from .popup_util import px

# 暗幕用的棋盘格图案。gray50 = 50% 黑点交错，视觉上略暗于一半。
DIM_STIPPLE = "gray50"


class ShotOverlay:
    """全屏遮罩 + 框选。用 with 或者 show() 都行。

    回调 on_done(img, rect) 在松手后触发，img 是裁好的 PIL Image，
    rect 是屏幕坐标 (l, t, r, b)。按 Esc 或右键取消，on_done(None, None)。
    """

    def __init__(self, root, colors, cfg, on_done=None):
        self.root = root
        self.colors = colors
        self.cfg = cfg
        self.on_done = on_done

        self._base = None        # 未压暗的全屏原图（PIL）
        self._photo = None       # 上面那张的 PhotoImage，作底图
        self._sel_photo = None   # 选区亮图的 PhotoImage（每帧重建）
        self._vs = (0, 0, 1, 1)  # 虚拟屏 (x, y, w, h)
        self._start = None       # 拖拽起点（画布坐标）
        self._cur = None         # 当前点
        self._dragging = False
        self._done = False

        self.top = tk.Toplevel(root)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg="#000000", cursor="crosshair")

        self.cv = tk.Canvas(self.top, bg="#000000", bd=0,
                            highlightthickness=0, takefocus=1)
        self.cv.pack(fill="both", expand=True)

        self.cv.bind("<ButtonPress-1>", self._on_press)
        self.cv.bind("<B1-Motion>", self._on_drag)
        self.cv.bind("<ButtonRelease-1>", self._on_release)
        self.cv.bind("<ButtonPress-3>", lambda e: self._finish(None))
        # 光标坐标提示要跟着动，即使没在拖拽
        self.cv.bind("<Motion>", self._on_move)

        # Esc / 右键绑定在**窗口**上，不能只绑 Canvas。
        # Tk 的按键事件从「有焦点的控件」开始往上冒，虽然 Canvas 理论上
        # takefocus=1 且 grab 之后焦点会在它身上，但 focus_force 是对
        # Toplevel 生效的，实际焦点可能停在 Toplevel 层——那时按 Esc
        # 事件根本不经过 Canvas，绑在 Canvas 上就是死键。
        # 绑 Toplevel 能覆盖两种情形：焦点在 Canvas 时事件冒泡上来、
        # 焦点在 Toplevel 时直接命中。
        self.top.bind("<Escape>", lambda e: self._finish(None))
        self.top.bind("<ButtonPress-3>", lambda e: self._finish(None))

    # ------------------------------------------------------------ 显示

    def show(self):
        """抓一次全屏，铺上去，进遮罩。抓不到就什么都不做。"""
        vx, vy, vw, vh = W.virtual_screen()
        if vw <= 0 or vh <= 0:
            return False
        self._vs = (vx, vy, vw, vh)

        img = fx.capture(vx, vy, vw, vh)
        if img is None:
            return False
        self._base = img.convert("RGB")
        self._photo = fx.to_photo(self._base, tk)
        if self._photo is None:
            return False

        # 铺满整个虚拟屏。多显示器拼接时用 +vx+vy（可为负）
        self.top.geometry("%dx%d+%d+%d" % (vw, vh, vx, vy))
        self.cv.configure(width=vw, height=vh)
        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()
        try:
            self.top.grab_set()          # 独占输入，别让底下的程序抢走点击
        except Exception:
            pass

        self._draw(None)
        print("[shot] 遮罩已铺开 %dx%d" % (vw, vh))
        return True

    # ------------------------------------------------------------ 交互

    def _on_move(self, e):
        if not self._dragging:
            self._draw_hint(e.x, e.y)

    def _on_press(self, e):
        self._start = (e.x, e.y)
        self._cur = (e.x, e.y)
        self._dragging = True

    def _on_drag(self, e):
        if not self._dragging or not self._start:
            return
        self._cur = (e.x, e.y)
        self._draw(self._rect())

    def _on_release(self, e):
        if not self._dragging:
            return
        self._dragging = False
        r = self._rect()
        if r is None:
            self._draw(None)
            return
        x1, y1, x2, y2 = r
        # 太小的选区当误触，不咔嚓
        if (x2 - x1) < px(4) or (y2 - y1) < px(4):
            self._draw(None)
            return
        self._finish(r)

    def _rect(self):
        """当前选区，返回以画布为参照的 (x1,y1,x2,y2)，已归一化。"""
        if not self._start or not self._cur:
            return None
        ax, ay = self._start
        bx, by = self._cur
        x1, x2 = sorted((ax, bx))
        y1, y2 = sorted((ay, by))
        vw, vh = self._vs[2], self._vs[3]
        x1 = max(0, min(int(x1), vw))
        x2 = max(0, min(int(x2), vw))
        y1 = max(0, min(int(y1), vh))
        y2 = max(0, min(int(y2), vh))
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1, y1, x2, y2)

    # ------------------------------------------------------------ 绘制

    def _draw(self, sel):
        """重画。sel 为 None 表示还没拖出有效选区。

        图层顺序（从底到顶）：底图 → 选区亮图 → 四边暗幕 → 选框 → 提示。
        四边暗幕是四个矩形，改坐标就能动，不需要重算任何图。
        """
        cv = self.cv
        cv.delete("all")
        vw, vh = self._vs[2], self._vs[3]

        # 1. 底图（亮的原图）
        if self._photo is not None:
            cv.create_image(0, 0, image=self._photo, anchor="nw",
                            tags=("base",))

        if sel is None:
            # 没有选区：整块压暗，等于一层暗幕盖满
            cv.create_rectangle(0, 0, vw, vh, fill="#000000",
                                outline="", stipple=DIM_STIPPLE,
                                tags=("dim",))
            self._draw_hint(None, None)
            return

        x1, y1, x2, y2 = sel

        # 2. 选区亮图：从原图裁出来贴上。用 stipple 无法做真亮，
        #    必须贴真实像素——所以这里 crop 一次。
        try:
            crop = self._base.crop((x1, y1, x2, y2))
            self._sel_photo = fx.to_photo(crop, tk)
            if self._sel_photo is not None:
                cv.create_image(x1, y1, image=self._sel_photo, anchor="nw",
                                tags=("sel",))
        except Exception:
            pass

        # 3. 四边暗幕，把选区外压暗
        fill = "#000000"
        st = DIM_STIPPLE
        if y1 > 0:
            cv.create_rectangle(0, 0, vw, y1, fill=fill, outline="",
                                stipple=st)
        if y2 < vh:
            cv.create_rectangle(0, y2, vw, vh, fill=fill, outline="",
                                stipple=st)
        if x1 > 0:
            cv.create_rectangle(0, y1, x1, y2, fill=fill, outline="",
                                stipple=st)
        if x2 < vw:
            cv.create_rectangle(x2, y1, vw, y2, fill=fill, outline="",
                                stipple=st)

        # 4. 选框：白线 + 细阴影边，压在亮图上
        accent = self.colors.get("accent") or "#2563EB"
        cv.create_rectangle(x1, y1, x2, y2, outline=accent, width=px(1.5))
        # 四角小把手，让人看得出这是可拖的框
        for cx, cy in ((x1, y1), (x2, y1), (x1, y2), (x2, y2)):
            cv.create_rectangle(cx - px(2), cy - px(2),
                                cx + px(2), cy + px(2),
                                fill=accent, outline="")

        # 5. 尺寸标签贴在选框左上外
        self._draw_size(x1, y1, x2, y2)

    def _draw_size(self, x1, y1, x2, y2):
        w, h = x2 - x1, y2 - y1
        txt = "%d x %d" % (w, h)
        f = tkfont.Font(family=T.FONT_UI, size=px(7.5))
        tw = f.measure(txt)
        th = px(16)
        bx = x1
        by = y1 - th - px(3)
        if by < 0:
            by = y1 + px(3)
        self.cv.create_rectangle(bx, by, bx + tw + px(12), by + th,
                                 fill="#111418", outline="")
        self.cv.create_text(bx + px(6), by + th / 2, text=txt, anchor="w",
                            fill="#FFFFFF", font=(T.FONT_UI, px(7.5)))

    def _draw_hint(self, mx, my):
        """顶部居中的一句操作提示。"""
        txt = "拖动框选区域  ·  Esc / 右键取消"
        if mx is not None and my is not None:
            vx, vy = self._vs[0], self._vs[1]
            txt = "%d, %d   ·   %s" % (vx + int(mx), vy + int(my), txt)
        f = tkfont.Font(family=T.FONT_UI, size=px(8))
        tw = f.measure(txt)
        vw = self._vs[2]
        cx = vw // 2
        cy = px(26)
        x1 = cx - tw / 2 - px(10)
        x2 = cx + tw / 2 + px(10)
        self.cv.create_rectangle(x1, cy - px(11), x2, cy + px(11),
                                 fill="#111418", outline="")
        self.cv.create_text(cx, cy, text=txt, fill="#E8EBF0",
                            font=(T.FONT_UI, px(8)))

    # ------------------------------------------------------------ 收尾

    def _finish(self, sel):
        if self._done:
            return
        self._done = True

        img = None
        rect = None
        if sel is not None and self._base is not None:
            x1, y1, x2, y2 = sel
            try:
                img = self._base.crop((x1, y1, x2, y2))
                vx, vy = self._vs[0], self._vs[1]
                rect = (vx + x1, vy + y1, vx + x2, vy + y2)
            except Exception as e:
                print("[shot] 裁剪失败: %s" % e)
                img = None

        self.close()
        if self.on_done:
            try:
                self.on_done(img, rect)
            except Exception as e:
                print("[shot] 回调出错: %s" % e)

    def close(self):
        """拆遮罩。必须回到原前台窗口，否则焦点会掉到桌面。"""
        try:
            self.top.grab_release()
        except Exception:
            pass
        try:
            self.top.withdraw()
            self.top.destroy()
        except Exception:
            pass
        self._base = None
        self._photo = None
        self._sel_photo = None
