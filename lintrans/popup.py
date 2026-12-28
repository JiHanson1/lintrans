# -*- coding: utf-8 -*-
"""划词翻译浮窗 —— 毛玻璃 + Canvas 全量渲染。

为什么不用 Tk 控件
-----------------
毛玻璃要窗口背景是半透明位图，而 Tk 的 Label/Frame 一定会用不透明色
刷满自己的矩形。只要往里放一个控件，玻璃上就会糊出一块死色，整块玻璃
立刻破功。所以这里连标题、语言芯片、工具条都是 Canvas item，
一行字一个 item，逐行排版 —— 代价是换行、滚动、点击判定都要手写。

玻璃怎么来的：fx.py 顶部有完整解释（自己 BitBlt 抓背景 + 高斯虚化）。

对外接口保持和旧版一致，app.py 不需要改：
  show(x, y, kind=..., **kw) / hide() / rects() / restyle(colors)
  set_langs / set_stage / src_code / dst_code / visible / kind / dropdown
"""
import re
import tkinter as tk
# 显式导入：tk.font 是子模块，裸 import tkinter 拿不到（AttributeError）
import tkinter.font as tkfont

from . import fx
from . import languages as L
from . import theme as T
from . import win32 as W
from .popup_util import px, wrap_text

PAD = px(14)

# 玻璃圆角。比工具栏大一点，浮窗尺寸更大，圆角太小会显得方。
ARC = px(11)


def _b64_of(blob):
    """PNG 字节 → PhotoImage 认的 base64 文本。"""
    import base64
    return base64.b64encode(blob).decode("ascii")


class Dropdown:
    """语言下拉。独立 Toplevel，同样不抢焦点。

    这个还保留 Tk 控件：下拉只是一个列表，面积小、生命周期短，
    做成玻璃收益不大，反而 Listbox 的滚动、键盘上下选都是现成的。
    """

    def __init__(self, owner, items, current, on_pick, x, y, width, colors):
        self.on_pick = on_pick
        self.closed = False
        c = colors
        self.top = tk.Toplevel(owner)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=c["bg"])

        self.frame = tk.Frame(self.top, bg=c["bg"],
                              highlightbackground=c["border"],
                              highlightthickness=1)
        self.frame.pack(fill="both", expand=True)

        row_h = px(26)
        max_rows = 9
        h = row_h * min(len(items), max_rows) + px(8)

        self.lb = tk.Listbox(
            self.frame, bd=0, highlightthickness=0, activestyle="none",
            bg=c["bg"], fg=c["fg"], selectbackground=c["accent_soft"],
            selectforeground=c["fg"], font=(T.FONT_UI, px(9)),
            exportselection=False, relief="flat")
        self.lb.pack(fill="both", expand=True, padx=px(4), pady=px(4))

        self.items = items
        sel_index = 0
        for i, (code, name) in enumerate(items):
            self.lb.insert("end", "   %s    %s" % (name, code))
            if code == current:
                sel_index = i

        self.lb.itemconfigure(sel_index, selectbackground=c["accent_soft"])
        self.lb.selection_clear(0, "end")
        self.lb.selection_set(sel_index)
        self.lb.see(sel_index)

        self.top.geometry("%dx%d+%d+%d" % (width, h, x, y))
        self._clamp(width, h)
        self.top.deiconify()
        self.top.update_idletasks()
        hwnd = W.hwnd_of_tk(self.top)
        W.set_no_activate(hwnd, True)
        W.set_round_region(hwnd, width, h, px(8))

        self.lb.bind("<ButtonRelease-1>", self._pick)
        self.lb.bind("<Return>", self._pick)
        self.lb.bind("<Escape>", lambda e: self.close())
        self.lb.bind("<MouseWheel>",
                     lambda e: self.lb.yview_scroll(-1 * (e.delta // 120), "units"))
        self.top.bind("<FocusOut>", lambda e: self.close())

    def _clamp(self, width, height):
        """把下拉挪回工作区内。

        宽度必须由调用方传进来，不能读 self.top.winfo_width()：
        这个方法在 deiconify() 之前调，窗口还没映射，winfo_width()
        返回的是 Tk 的默认值 1，拿它去拼 geometry 会把窗口压成 1px 宽。
        """
        try:
            cx = self.top.winfo_x()
        except Exception:
            return
        l, t, r, b = W.work_area(cx, self.top.winfo_y())
        nx = min(max(cx, l + px(4)), r - width - px(4))
        ny = self.top.winfo_y()
        if ny + height > b:
            ny = max(t + px(4), b - height - px(4))
        self.top.geometry("%dx%d+%d+%d" % (width, height, nx, ny))

    def _pick(self, event=None):
        if self.closed:
            return
        sel = self.lb.curselection()
        if not sel:
            return
        code = self.items[sel[0]][0]
        self.close()
        try:
            self.on_pick(code)
        except Exception:
            pass

    def rect(self):
        try:
            return (self.top.winfo_x(), self.top.winfo_y(),
                    self.top.winfo_x() + self.top.winfo_width(),
                    self.top.winfo_y() + self.top.winfo_height())
        except Exception:
            return None

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.top.destroy()
        except Exception:
            pass


class Popup:
    """翻译浮窗。所有内容画在 Canvas 上，窗口背景是虚化玻璃。"""

    def __init__(self, root, colors, cfg,
                 on_copy=None, on_speak=None, on_save=None, on_history=None,
                 on_swap=None, on_lang=None, on_close=None, on_retry=None):
        self.root = root
        self.colors = colors
        self.cfg = cfg
        self.on_copy = on_copy
        self.on_speak = on_speak
        self.on_save = on_save
        self.on_history = on_history
        self.on_swap = on_swap
        self.on_lang = on_lang
        self.on_close = on_close
        self.on_retry = on_retry

        self.visible = False
        self.kind = None
        self.dropdown = None
        self.src_code = cfg["src_lang"]
        self.dst_code = cfg["dst_lang"]
        self.current_text = ""
        self.current_result = None
        self._anchor = (0, 0)
        self._alpha_target = float(cfg["opacity"])

        self.width = px(cfg["window_width"])
        self.max_h = px(440)

        self._magic = "#02040A"
        self.hwnd = None
        self._glass = None
        self._photo = None
        self._img_bytes = b""
        self._img_prompt = ""
        self._items = []            # (tag, rect, callback) 供点击命中测试
        self._scroll = 0
        self._needs_scroll = False
        self._win_h = 0             # 当前窗口总高（含边距）
        self._content_h = 0
        # 上一次摆好的窗口几何 (x, y, w, h)。show() 里由 _place() 写入，
        # 但 restyle()/set_stage() 可能在没有 show 过的情况下被调到，
        # 所以这里先给个安全值，别让它们读属性就崩。
        self._cur_geom = (0, 0, self.width + 2, 0)
        self._tool_rects = {}
        self._tool_y = 0
        self._stage_iid = None
        self._dots_iid = None
        self._dots_x = 0
        self._dots_y = 0
        self._anim_step = 0
        self._gimg = None
        self._img_wh = (0, 0)       # 缩略图实际尺寸，点击开大图时用
        self._ticker = None
        self._toast_mask = None

        # 排版状态：当前正在画的那一行的 y
        self._y = 0
        self._draw = []

        self.top = tk.Toplevel(root)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=self._magic)
        try:
            self.top.attributes("-transparentcolor", self._magic)
        except Exception:
            pass

        self.cv = tk.Canvas(self.top, bg=self._magic, bd=0,
                            highlightthickness=0, takefocus=0)
        self.cv.pack(fill="both", expand=True)

        self.cv.bind("<Motion>", self._on_motion)
        self.cv.bind("<Leave>", lambda e: self._set_hover(None))
        self.cv.bind("<Button-1>", self._on_click)
        self.cv.bind("<MouseWheel>", self._on_wheel)
        self.top.bind("<Escape>", lambda e: self.hide())
        self.top.bind("<MouseWheel>", self._on_wheel)

        self._hover_key = None

    # ================================================================ 尺寸

    def _wrap(self):
        """文字排版宽度。"""
        return self.width - PAD * 2 - px(4)

    # ================================================================ 绘制原语

    def _item(self, kind, **kw):
        """记录一个可点击区域，供 _on_click 命中测试。

        Canvas 没有"控件"概念，点击只能靠几何判断，
        所以每画一个按钮就顺手把矩形和回调存起来。
        """
        tag = "it%d" % len(self._items)
        self._items.append({"tag": tag, "kind": kind, "hover": False, **kw})
        return tag

    def _text(self, x, y, text, size=9, color=None, anchor="nw", bold=False,
              width=None, tag=None, clickable=False):
        c = self.colors
        kw = {}
        if tag:
            kw["tags"] = (tag,)
        iid = self.cv.create_text(
            x, y, text=text, anchor=anchor,
            fill=color or c["fg"],
            font=(T.FONT_UI, px(size), "bold" if bold else "normal"),
            width=width or 0, justify="left", **kw)
        if clickable:
            self.cv.tag_bind(iid, "<Button-1>",
                             lambda e, t=tag: self._fire_tag(t))
            self.cv.tag_bind(iid, "<Enter>", lambda e, t=tag: self._hover_tag(t, True))
            self.cv.tag_bind(iid, "<Leave>", lambda e, t=tag: self._hover_tag(t, False))
            try:
                self.cv.itemconfigure(iid, activefill=self.colors["accent"])
            except Exception:
                pass
        return iid

    def _fire_tag(self, tag):
        for it in self._items:
            if it["tag"] == tag and it.get("cb"):
                cb = it["cb"]
                try:
                    cb()
                except Exception as e:
                    print("[popup] 点击回调失败: %s" % e)
                return

    def _hover_tag(self, tag, on):
        for it in self._items:
            if it["tag"] == tag:
                it["hover"] = on
                break
        try:
            self.cv.configure(cursor="hand2" if on else "arrow")
        except Exception:
            pass

    # ================================================================ 布局引擎

    def _reset(self):
        self.cv.delete("all")
        self._items = []
        self._scroll = 0
        self._content_h = 0
        self._draw = []

    def _chip(self, x, y, code):
        """画一个语言芯片，返回它的宽度。"""
        c = self.colors
        name = L.name(code)
        f = tkfont.Font(family=T.FONT_UI, size=px(8.5))
        tw = f.measure(name)
        w = tw + px(22)
        h = px(21)

        tag = self._item("chip", code=code)
        self.cv.create_rectangle(x, y, x + w, y + h, fill=c["chip"],
                                 outline="", tags=(tag,))
        self.cv.create_text(x + px(7), y + h / 2, text=name, anchor="w",
                            fill=c["chip_fg"],
                            font=(T.FONT_UI, px(8.5)), tags=(tag,))
        self.cv.create_text(x + w - px(8), y + h / 2, text="▾", anchor="e",
                            fill=c["fg_faint"],
                            font=(T.FONT_UI, px(7)), tags=(tag,))
        self.cv.tag_bind(tag, "<Button-1>",
                         lambda e, cx=x, cy=y, cw=w: self._open_dropdown_at(
                             cx, cy, cw, code))
        self.cv.tag_bind(tag, "<Enter>",
                         lambda e: self.cv.configure(cursor="hand2"))
        self.cv.tag_bind(tag, "<Leave>",
                         lambda e: self.cv.configure(cursor="arrow"))
        return w

    # ================================================================ 头部

    def _draw_header(self, mode="translate"):
        """画顶栏：语言芯片（或模式标签）+ 关闭按钮。返回占用高度。"""
        c = self.colors
        y = PAD
        h = px(21)

        if mode == "translate":
            w1 = self._chip(PAD, y, self.src_code)
            # 交换按钮
            sx = PAD + w1 + px(2)
            tag = self._item("swap")
            self.cv.create_text(sx + px(13), y + h / 2, text="⇄",
                                anchor="center", fill=c["fg_sub"],
                                font=(T.FONT_UI, px(11)), tags=(tag,))
            self.cv.tag_bind(tag, "<Button-1>", lambda e: self._swap())
            self.cv.tag_bind(tag, "<Enter>", lambda e: (
                self.cv.itemconfigure(tag, fill=c["accent"]),
                self.cv.configure(cursor="hand2")))
            self.cv.tag_bind(tag, "<Leave>", lambda e: (
                self.cv.itemconfigure(tag, fill=c["fg_sub"]),
                self.cv.configure(cursor="arrow")))
            self._chip(sx + px(28), y, self.dst_code)
        else:
            label = "解释" if mode == "explain" else "生图"
            tag = self._item("mode")
            self.cv.create_text(PAD, y + h / 2, text=label, anchor="w",
                                fill=c["fg_sub"], font=(T.FONT_UI, px(9)),
                                tags=(tag,))

        # 关闭按钮（右上）
        x = self.width - PAD - px(14)
        tag = self._item("close")
        self.cv.create_text(x, y + h / 2, text="✕", anchor="center",
                            fill=c["fg_faint"], font=(T.FONT_UI, px(9)),
                            tags=(tag,))
        self.cv.tag_bind(tag, "<Button-1>",
                         lambda e: self.hide(from_user=True))
        self.cv.tag_bind(tag, "<Enter>", lambda e: (
            self.cv.itemconfigure(tag, fill=c["fg"]),
            self.cv.configure(cursor="hand2")))
        self.cv.tag_bind(tag, "<Leave>", lambda e: (
            self.cv.itemconfigure(tag, fill=c["fg_faint"]),
            self.cv.configure(cursor="arrow")))

        return y + h + px(7)

    # ================================================================ 正文

    def _para(self, y, text, size=9, color=None, weight="normal"):
        """画一段自动换行的文字，返回新的 y。"""
        c = self.colors
        font = (T.FONT_UI, px(size), weight)
        wid = self._wrap()
        lines = wrap_text(text, font, wid)
        lh = int(px(size) * 1.55)
        for ln in lines:
            self.cv.create_text(PAD, y, text=ln, anchor="nw",
                                fill=color or c["fg"], font=font)
            y += lh
        return y

    def _gap(self, y, h):
        return y + px(h)

    def _rule(self, y):
        c = self.colors
        self.cv.create_line(PAD, y, self.width - PAD, y,
                            fill=self._rule_color(), width=1)
        return y

    def _rule_color(self):
        return self.colors["border"] if self.colors["name"] == "light" \
            else "#434956"

    # ================================================================ 工具条

    def _draw_tools(self, y, enabled=(), save_label="收藏", save_cb=None):
        """底部动作条：朗读/复制/收藏/记录 + 右侧耗时。返回新的 y。"""
        c = self.colors
        y = self._gap(y, 4)
        self._rule(y)
        y += px(9)
        ty = y
        x = PAD
        h = px(18)

        actions = (
            ("speak", "朗读", self._speak),
            ("copy", "复制", self._copy),
            ("save", save_label, save_cb or self._save),
            ("history", "记录", self._history),
        )
        self._tool_rects = {}
        for key, label, cb in actions:
            f = tkfont.Font(family=T.FONT_UI, size=px(8.5))
            tw = f.measure(label)
            on = key in enabled or key == "history"
            col = c["fg_sub"] if on else c["fg_faint"]

            tag = self._item("tool", key=key, cb=cb if on else None)
            iid = self.cv.create_text(x, ty + h / 2, text=label, anchor="w",
                                      fill=col, font=(T.FONT_UI, px(8.5)),
                                      tags=(tag,))
            if on:
                self.cv.tag_bind(tag, "<Button-1>",
                                 lambda e, t=tag: self._fire_tag(t))
                self.cv.tag_bind(tag, "<Enter>", lambda e, i=iid: (
                    self.cv.itemconfigure(i, fill=c["accent"]),
                    self.cv.configure(cursor="hand2")))
                self.cv.tag_bind(tag, "<Leave>", lambda e, i=iid: (
                    self.cv.itemconfigure(i, fill=c["fg_sub"]),
                    self.cv.configure(cursor="arrow")))
            else:
                self.cv.tag_bind(tag, "<Enter>",
                                 lambda e: self.cv.configure(cursor="arrow"))
            self._tool_rects[key] = iid
            x += tw + px(13)

        return ty + h

    def _set_elapsed(self, text):
        """右下角耗时。画在工具条同一行，右对齐。"""
        c = self.colors
        self.cv.delete("elapsed")
        if not text:
            return
        self.cv.create_text(self.width - PAD, self._tool_y + px(9),
                            text=text, anchor="e", fill=c["fg_faint"],
                            font=(T.FONT_UI, px(8)), tags=("elapsed",))

    # ================================================================ 各状态

    def render_loading(self, text, src_text):
        c = self.colors
        self.kind = "loading"
        self._reset()
        self.current_text = text
        self.current_result = None

        y = self._draw_header("translate")
        y = self._para(y, src_text, size=9, color=c["fg_sub"])
        y = self._gap(y, 8)

        # 「翻译中 · · ·」三点动画
        self._dots_y = y
        self._dots_x = PAD + tkfont.Font(
            family=T.FONT_UI, size=px(9.5)).measure("翻译中") + px(1)
        self.cv.create_text(PAD, y, text="翻译中", anchor="nw",
                            fill=c["fg_faint"], font=(T.FONT_UI, px(9.5)))
        self._dots_iid = self.cv.create_text(
            self._dots_x, y, text="·", anchor="nw", fill=c["accent"],
            font=(T.FONT_UI, px(9.5)))
        self._anim_step = 0
        self._start_dots()

        y = self._gap(y, px(9.5) * 1.55 + 6)
        self._tool_y = self._draw_tools(y, enabled=())
        self._set_elapsed("")
        self._finish()

    def _start_dots(self):
        if self._ticker:
            self._ticker.cancel()
        self._ticker = fx.Ticker(self.top)

        def tick():
            if not self.visible or self.kind not in ("loading", "explain_busy",
                                                     "image_busy"):
                return
            try:
                if not self.cv.winfo_exists():
                    return
                self._anim_step = (self._anim_step + 1) % 4
                self.cv.itemconfigure(self._dots_iid,
                                      text="·" * (1 + self._anim_step))
                self.top.after(300, tick)
            except Exception:
                pass

        tick()

    def render_result(self, text, src_text, res, src_hint=""):
        c = self.colors
        self.kind = "result"
        self._reset()
        self.current_text = text
        self.current_result = res

        if res and res.src:
            self.src_code = res.src
        if res and res.dst:
            self.dst_code = res.dst

        y = self._draw_header("translate")

        if src_text:
            shown = src_text if len(src_text) <= 200 else src_text[:200] + "…"
            y = self._para(y, shown, size=9, color=c["fg_sub"])
            y = self._gap(y, 8)

        main = res.text if res else ""
        y = self._para(y, main, size=float(self.cfg["font_size"]),
                       color=c["fg"])

        if res and res.phonetic:
            y = self._gap(y, 4)
            y = self._para(y, "/%s/" % res.phonetic.strip("/"), size=8.5,
                           color=c["fg_faint"])

        if res and getattr(res, "flipped", False):
            y = self._gap(y, 6)
            y = self._para(y, "原文已是%s，本次自动译为%s" % (
                L.name(res.src), L.name(res.dst)), size=8,
                color=c["fg_faint"])

        if res and res.pos:
            y = self._gap(y, 11)
            self._rule(y)
            y += px(9)
            for entry in res.pos[:4]:
                pos = (entry.get("pos") or "").strip()
                terms = "，".join(entry.get("terms") or [])
                if pos:
                    self.cv.create_text(PAD, y, text=pos, anchor="nw",
                                        fill=c["fg_faint"],
                                        font=(T.FONT_UI, px(7.5)))
                self._para_at(PAD + px(46), y, terms, size=9,
                              color=c["fg_sub"], width=self._wrap() - px(46))
                y += int(px(9) * 1.55) + px(4)

        eng = res.engine if res else ""
        ms = int(round((res.elapsed if res else 0) * 1000))
        self._tool_y = self._draw_tools(y, enabled=("copy", "speak", "save"))
        self._set_elapsed("%s · %dms" % (eng, ms) if eng else "")
        self._finish()

    def _para_at(self, x, y, text, size=9, color=None, width=200):
        """在指定 x 处画换行文字，返回结束 y。术语列表用。"""
        c = self.colors
        font = (T.FONT_UI, px(size))
        lines = wrap_text(text, font, width)
        lh = int(px(size) * 1.55)
        for ln in lines:
            self.cv.create_text(x, y, text=ln, anchor="nw",
                                fill=color or c["fg"], font=font)
            y += lh
        return y

    def render_error(self, text, src_text, msg):
        c = self.colors
        self.kind = "error"
        self._reset()
        self.current_text = text
        self.current_result = None

        y = self._draw_header("translate")
        if src_text:
            y = self._para(y, src_text, size=9, color=c["fg_sub"])
            y = self._gap(y, 8)
        y = self._para(y, msg, size=9.5, color=c["err"])

        if self.on_retry:
            y = self._gap(y, 6)
            tag = self._item("retry", cb=self.on_retry)
            self.cv.create_text(PAD, y, text="重试 ›", anchor="nw",
                                fill=c["accent"], font=(T.FONT_UI, px(9)),
                                tags=(tag,))
            self.cv.tag_bind(tag, "<Button-1>",
                             lambda e, t=tag: self._fire_tag(t))
            self.cv.tag_bind(tag, "<Enter>",
                             lambda e: self.cv.configure(cursor="hand2"))
            self.cv.tag_bind(tag, "<Leave>",
                             lambda e: self.cv.configure(cursor="arrow"))
            y += int(px(9) * 1.55)

        self._tool_y = self._draw_tools(y, enabled=())
        self._set_elapsed("")
        self._finish()

    def render_busy(self, mode, text, stage=""):
        c = self.colors
        self.kind = mode + "_busy"
        self._reset()
        self.current_text = text
        self.current_result = None

        y = self._draw_header(mode)
        if text:
            shown = text if len(text) <= 200 else text[:200] + "…"
            y = self._para(y, shown, size=9, color=c["fg_sub"])
            y = self._gap(y, 8)

        head = "思考中" if mode == "explain" else "生成中"
        self.cv.create_text(PAD, y, text=head, anchor="nw",
                            fill=c["fg_faint"], font=(T.FONT_UI, px(9.5)))
        self._dots_x = PAD + tkfont.Font(
            family=T.FONT_UI, size=px(9.5)).measure(head) + px(1)
        self._dots_iid = self.cv.create_text(
            self._dots_x, y, text="·", anchor="nw", fill=c["accent"],
            font=(T.FONT_UI, px(9.5)))
        self._anim_step = 0
        self._start_dots()
        y += int(px(9.5) * 1.55)

        if stage:
            y = self._gap(y, 6)
            self._stage_iid = self.cv.create_text(
                PAD, y, text=stage, anchor="nw", fill=c["fg_faint"],
                font=(T.FONT_UI, px(8.5)), width=self._wrap(),
                justify="left")
            y += int(px(8.5) * 1.55)
        else:
            self._stage_iid = None

        self._tool_y = self._draw_tools(y, enabled=())
        self._set_elapsed("")
        self._finish()

    def set_stage(self, text):
        try:
            if getattr(self, "_stage_iid", None) and \
                    self.cv.type(self._stage_iid):
                self.cv.itemconfigure(self._stage_iid, text=text)
                self._fit_height()
        except Exception:
            pass

    def render_explain(self, text, content, ms=0, source=""):
        c = self.colors
        self.kind = "explain"
        self._reset()
        self.current_text = text
        self.current_result = None

        y = self._draw_header("explain")
        if text:
            shown = text if len(text) <= 200 else text[:200] + "…"
            y = self._para(y, shown, size=9, color=c["fg_sub"])
            y = self._gap(y, 9)

        # 模型爱用 markdown 的 ** 和 ###，这里不是渲染器，直接剥掉
        body = re.sub(r"\*\*(.+?)\*\*", r"\1", content or "")
        body = re.sub(r"^#{1,6}\s*", "", body, flags=re.M)
        body = re.sub(r"^\s*[-*]\s+", "· ", body, flags=re.M).strip()

        y = self._para(y, body, size=float(self.cfg["font_size"]))

        self._tool_y = self._draw_tools(y, enabled=("copy", "speak", "save")
                                        if body else ())
        self._set_elapsed(source or ("本地模型 · %.1fs" % (ms / 1000.0)
                                     if ms else ""))
        self._finish()

    def render_image(self, text, png_bytes, prompt="", ms=0):
        c = self.colors
        self.kind = "image"
        self._reset()
        self.current_text = text
        self.current_result = None
        self._img_bytes = png_bytes
        self._img_prompt = prompt

        y = self._draw_header("image")

        # 先按 wrap 宽缩图，再把实际尺寸算进去
        try:
            from io import BytesIO
            from PIL import Image as PILImage
            im = PILImage.open(BytesIO(png_bytes))
            iw, ih = im.size
            maxw = self._wrap()
            if iw > maxw:
                ih = int(ih * maxw / float(iw))
                iw = maxw
            im = im.convert("RGBA").resize((iw, ih), PILImage.LANCZOS)
            self._gimg = fx.to_photo(im, tk)
            if self._gimg:
                itag = self._item("imgpreview")
                self.cv.create_image(PAD, y, image=self._gimg, anchor="nw",
                                     tags=(itag,))
                # 点图开大窗。浮窗本身宽 360、图片被压成 strip，
                # 细节根本看不清，所以给一个"看原图"的出口。
                self._img_wh = (iw, ih)
                self.cv.tag_bind(itag, "<Button-1>",
                                 lambda e: self._open_image())
                self.cv.tag_bind(itag, "<Enter>", lambda e: self.cv.configure(
                    cursor="hand2"))
                self.cv.tag_bind(itag, "<Leave>", lambda e: self.cv.configure(
                    cursor="arrow"))
                y += ih + px(6)
                # 图片下方补一行极淡的提示，否则用户不会知道能点。
                # 字号比正文小一档、颜色用 fg_faint，读起来是"附注"而不是
                # 正文的一段；行高按字号 ×1.6 走，跟 _para 的行距保持一致。
                self.cv.create_text(
                    PAD, y, text="点击查看大图", anchor="nw",
                    fill=c["fg_faint"], font=(T.FONT_UI, px(7.5)))
                y += int(px(7.5) * 1.6) + px(3)
        except Exception as e:
            self.cv.create_text(PAD, y, text="图片预览失败：%s" % e, anchor="nw",
                                fill=c["err"], font=(T.FONT_UI, px(9)),
                                width=self._wrap())
            y += int(px(9) * 1.55)

        if prompt:
            shown = prompt if len(prompt) <= 90 else prompt[:90] + "…"
            y = self._para(y, "提示词：" + shown, size=8, color=c["fg_faint"])

        self._tool_y = self._draw_tools(y, enabled=("save",),
                                        save_label="存图",
                                        save_cb=self._save_image)
        self._set_elapsed("ComfyUI · %.1fs" % (ms / 1000.0) if ms else "ComfyUI")
        self._finish()

    # ================================================================ 完成布局

    def _finish(self):
        """所有 item 画完了：算总高、抓玻璃、贴上去、摆窗口。"""
        self.top.update_idletasks()
        bbox = self.cv.bbox("all")
        if not bbox:
            return
        content_h = bbox[3] + PAD
        self._content_h = content_h

        self._needs_scroll = content_h > self.max_h
        view_h = min(content_h, self.max_h)
        self._win_h = view_h

        self.cv.configure(width=self.width, height=view_h, scrollregion=(
            0, 0, self.width, max(content_h, view_h)))
        self.cv.yview_moveto(0)

    def _fit_height(self):
        """内容变高变矮之后，重新量一次窗口高度并跟着调整。

        生图的 stage 文案是分批刷新的（"先把中文译成英文提示词" →
        "排队中" → "第 3/20 步"），每换一句行数可能就变了，
        窗口要跟着长高/缩回，不然文字会被卡在窗口外面看不见。

        不动宽度、不动位置：宽度变了要重算整篇折行，位置变了窗口会乱跳。
        高度变化在 1~2 行内，重新抓一次玻璃（3~5ms）完全承受得起。
        """
        try:
            if not self.visible:
                return
            self.top.update_idletasks()
            bbox = self.cv.bbox("all")
            if not bbox:
                return
            content_h = bbox[3] + PAD
            if abs(content_h - self._content_h) < 2:
                return                  # 高度没实质变化，别白抓一次屏
            self._content_h = content_h

            view_h = min(content_h, self.max_h)
            self._win_h = view_h
            self._needs_scroll = content_h > self.max_h
            self.cv.configure(height=view_h, scrollregion=(
                0, 0, self.width, max(content_h, view_h)))

            # 高度按原来贴着的那条边对齐：以窗口中心为轴比较自然
            x, y, w, h = self._cur_geom
            if y + h / 2 > self._anchor[1]:
                ny = y             # 在锚点下方展开，顶边不动
            else:
                ny = y - (view_h + 2 - h)   # 向上展开，底边不动
            ny = max(W.work_area(*self._anchor)[1] + px(6), int(ny))

            w = self.width + 2
            h = view_h + 2
            self._cur_geom = (x, ny, w, h)
            self.top.geometry("%dx%d+%d+%d" % (w, h, x, ny))
            self._apply_glass(w, h, x, ny)
            self.cv.tag_lower("glass")
        except Exception:
            pass

    def _apply_glass(self, w, h, x, y):
        card, _ = fx.glass_card(
            x, y, w, h, self.colors["glass_base"],
            strength=float(self.cfg["glass_strength"]),
            radius=ARC, blur=max(12, int(w / 24)),
            border=self.colors["glass_border"], hi=0.28,
            # 明度约束区间随主题走：浅色主题是「别比 base 暗太多」，
            # 深色主题是「别比 base 亮太多」。传错的话深色主题下
            # 白色网页会把玻璃透成一片白，亮色字就看不见了。
            band=self.colors.get("glass_band") or (26, 14))
        if card is None:
            return False
        self._glass = fx.to_photo(card, tk)
        if not self._glass:
            return False
        self.cv.delete("glass")
        self.cv.create_image(0, 0, image=self._glass, anchor="nw",
                             tags=("glass",))
        self.cv.tag_lower("glass")
        return True

    # ================================================================ 显示

    def show(self, x, y, kind="loading", **kw):
        self._anchor = (x, y)
        self.hide_dropdown()

        if kind == "loading":
            self.render_loading(kw["text"], kw["src_text"])
        elif kind == "result":
            self.render_result(kw["text"], kw["src_text"], kw["res"])
        elif kind == "error":
            self.render_error(kw["text"], kw["src_text"], kw["msg"])
        elif kind == "explain_busy":
            self.render_busy("explain", kw.get("text", ""))
        elif kind == "image_busy":
            self.render_busy("image", kw.get("text", ""), kw.get("stage", ""))
        elif kind == "explain":
            self.render_explain(kw["text"], kw["content"],
                                kw.get("ms", 0), kw.get("source", ""))
        elif kind == "image":
            self.render_image(kw["text"], kw["png"], kw.get("prompt", ""),
                              kw.get("ms", 0))

        total = self._content_h
        self._place(total)
        wx, wy, ww, wh = self._cur_geom

        self.top.update_idletasks()
        self._apply_glass(ww, wh, wx, wy)
        # 玻璃是后贴的，必须压到最底层，否则会盖住文字
        self.cv.tag_lower("glass")

        self.top.geometry("%dx%d+%d+%d" % (ww, wh, wx, wy))
        self.top.update_idletasks()
        self.top.deiconify()
        self.top.lift()
        self.visible = True
        self._apply_native(ww, wh)
        self._animate_in(wx, wy, ww, wh)

    def _place(self, total_h):
        """算窗口位置与最终尺寸，写进 self._cur_geom。"""
        l, t, r, b = W.work_area(*self._anchor)
        w = self.width + 2
        h = min(total_h, self.max_h) + 2
        cx, cy = self._anchor

        x = cx - px(12)
        if x + w > r - px(6):
            x = r - w - px(6)
        x = max(x, l + px(6))

        y = cy + px(16)
        if y + h > b - px(6):
            y = cy - h - px(16)
        if y < t + px(6):
            y = t + px(6)
        if y + h > b - px(6):
            y = max(t + px(6), b - h - px(6))

        self._cur_geom = (x, y, w, h)

    def _apply_native(self, w, h):
        try:
            self.top.update_idletasks()
            if not self.hwnd:
                self.hwnd = W.hwnd_of_tk(self.top)
                W.set_no_activate(self.hwnd, True)
            # 不切 WindowRgn：玻璃图自带圆角抗锯齿，系统再切一次会把边缘啃出锯齿
        except Exception:
            pass

    def _animate_in(self, x, y, w, h):
        """出场：淡入 + 上滑 + 极轻微的纵向"落定"。"""
        try:
            self.top.attributes("-alpha", 0.0)
        except Exception:
            return
        if self._ticker:
            self._ticker.cancel()
        self._ticker = fx.Ticker(self.top)

        dy = px(9)
        tgt = self._alpha_target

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

        self._ticker.run(175, frame, on_done=done, ease=fx.ease_out_quint)

    def hide(self, from_user=False):
        self.hide_dropdown()
        if not self.visible:
            return
        self.visible = False
        self.kind = None
        if self._ticker:
            self._ticker.cancel()
        try:
            self.top.withdraw()
        except Exception:
            pass
        if from_user and self.on_close:
            self.on_close()

    # ================================================================ 滚动与命中

    def _on_wheel(self, event):
        if not self._needs_scroll:
            return
        self.cv.yview_scroll(-1 * (event.delta // 120), "units")
        return "break"

    def _on_motion(self, event):
        # 只有带 tag 的 item 会自己响应 Enter/Leave；这里处理滚动区光标
        pass

    def _on_click(self, event):
        pass

    def _set_hover(self, key):
        self._hover_key = key

    # ================================================================ 下拉

    def _open_dropdown_at(self, cx, cy, cw, code):
        """在画布坐标 (cx, cy) 的芯片下方打开下拉。"""
        self.hide_dropdown()
        is_src = (code == self.src_code)
        items = ([(c, n) for c, n, _, _ in L.LANGUAGES]
                 if is_src else list(L.TARGET_CHOICES))

        x = self.top.winfo_x() + cx - px(2)
        y = self.top.winfo_y() + cy + px(23)

        def picked(new_code):
            if is_src:
                self.src_code = new_code
            else:
                self.dst_code = new_code
            if self.on_lang:
                self.on_lang(self.src_code, self.dst_code, self.current_text)

        self.dropdown = Dropdown(self.top, items, code, picked, x, y,
                                 px(168), self.colors)

    def hide_dropdown(self):
        if self.dropdown:
            self.dropdown.close()
            self.dropdown = None

    # ================================================================ 对外

    def set_langs(self, src, dst):
        self.src_code, self.dst_code = src, dst

    def rects(self):
        out = []
        if self.visible:
            try:
                out.append((self.top.winfo_x(), self.top.winfo_y(),
                            self.top.winfo_x() + self.top.winfo_width(),
                            self.top.winfo_y() + self.top.winfo_height()))
            except Exception:
                pass
        if self.dropdown and not self.dropdown.closed:
            r = self.dropdown.rect()
            if r:
                out.append(r)
        return out

    def restyle(self, colors):
        """主题切换：重画当前状态。"""
        self.colors = colors
        if not self.visible:
            return
        kind = self.kind
        try:
            if kind == "result" and self.current_result is not None:
                self.render_result(self.current_text, self.current_text,
                                   self.current_result)
            elif kind == "error":
                self.render_error(self.current_text, "", "出错了")
            else:
                return
            wx, wy, ww, wh = self._cur_geom
            self._apply_glass(ww, wh, wx, wy)
            self.cv.tag_lower("glass")
        except Exception:
            pass

    # ================================================================ 工具动作

    def _copy(self):
        if self.current_result and self.current_result.text and self.on_copy:
            self.on_copy(self.current_result.text)

    def _speak(self):
        if not self.on_speak:
            return
        src = self.current_result.text if self.current_result \
            else self.current_text
        self.on_speak(src, self.dst_code)

    def _save(self):
        if self.current_result and self.on_save:
            self.on_save(self.current_text, self.current_result)
            self._flash_label("save", "已存")

    def _history(self):
        if self.on_history:
            self.on_history()

    def _save_image(self):
        blob = self._img_bytes
        if not blob:
            return
        try:
            from tkinter import filedialog
            import time as _t
            p = filedialog.asksaveasfilename(
                parent=self.top, defaultextension=".png",
                initialfile="lintrans-%d.png" % int(_t.time()),
                filetypes=[("PNG 图片", "*.png")])
            if not p:
                return
            with open(p, "wb") as f:
                f.write(blob)
            self._flash_label("save", "已保存")
        except Exception as e:
            print("[image] 存图失败: %s" % e)

    def _open_image(self):
        """点缩略图 → 开一个独立窗口看原图。

        为什么要单独开窗而不是把浮窗撑大：浮窗宽度是固定的 360（排版
        全靠它折算行宽），把它撑宽会连锁改动折行、玻璃尺寸、定位锚点，
        为了看一眼图不值得。单独一个窗口更干净，也能任意缩放。

        窗口用一个 Label 装 PhotoImage——这里不追求玻璃质感，
        看图时要的是"图像本身不被打扰"，铺一层玻璃反而干扰判断。
        限制在屏幕工作区内，超大图先缩到能看全，不让人拖着窗口找。
        """
        blob = self._img_bytes
        if not blob:
            return
        try:
            from io import BytesIO
            from PIL import Image as PILImage
            im = PILImage.open(BytesIO(blob)).convert("RGBA")
        except Exception as e:
            print("[image] 打开失败: %s" % e)
            return

        try:
            win = tk.Toplevel(self.top)
            win.title("图片预览")
            win.configure(bg=self.colors["bg"])
            win.attributes("-topmost", True)

            # 能不能装下：留出标题栏和边框的余量，按工作区缩放而不是整屏
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            maxw, maxh = int(sw * 0.86), int(sh * 0.82)
            iw, ih = im.size
            k = min(1.0, maxw / float(iw), maxh / float(ih))
            if k < 1.0:
                im = im.resize((max(1, int(iw * k)), max(1, int(ih * k))),
                               PILImage.LANCZOS)

            # PhotoImage 必须挂在窗口上持有引用，否则会被回收成空白
            ph = fx.to_photo(im, tk)
            if ph is None:
                win.destroy()
                return
            win._ph = ph
            lb = tk.Label(win, image=ph, bd=0, bg=self.colors["bg"])
            lb.pack(fill="both", expand=True)

            # 居中出现，比贴着浮窗更接近"看大图"的预期
            w, h = ph.width(), ph.height()
            cx = self.top.winfo_x() + self.width // 2 + (self.top.winfo_width()
                                                         - self.width) // 2
            cy = self.top.winfo_y() + self.top.winfo_height() // 2
            win.geometry("%dx%d+%d+%d" % (
                w, h, max(0, cx - w // 2), max(0, cy - h // 2)))
            win.bind("<Escape>", lambda e: win.destroy())
            lb.bind("<Button-1>", lambda e: win.destroy())
            win.focus_set()
        except Exception as e:
            print("[image] 预览窗口失败: %s" % e)

    def _flash_label(self, key, text):
        """把工具条某个按钮的文字临时改一下再改回来。"""
        try:
            iid = self._tool_rects.get(key)
            if not iid:
                return
            self.cv.itemconfigure(iid, text=text, fill=self.colors["accent"])

            def back():
                try:
                    orig = "存图" if self.kind == "image" else "收藏"
                    self.cv.itemconfigure(iid, text=orig,
                                          fill=self.colors["fg_sub"])
                except Exception:
                    pass
            self.top.after(1200, back)
        except Exception:
            pass

    def _swap(self):
        if self.src_code == "auto":
            if self.current_result and self.current_result.src:
                self.src_code = self.current_result.src
            else:
                self.src_code = "en"
        self.src_code, self.dst_code = self.dst_code, self.src_code
        if self.on_swap:
            self.on_swap(self.src_code, self.dst_code, self.current_text)
