# -*- coding: utf-8 -*-
"""设置窗口 + 历史/收藏面板。普通窗口，有标题栏，能拖能关。"""
import tkinter as tk
from tkinter import ttk

from . import engine as E
from . import languages as L
from . import llm
from . import search as S
from . import speak as SP
from . import store
from . import theme as T

FONT = T.FONT_UI


def _clip(s, px_wide, font_px=7.0):
    """按像素宽度截断——中英混排按字符数截一定错。

    汉字约占 font_px*2，ASCII 约占 font_px。超宽就砍尾加省略号。
    这样「The committee decided to postpone…」和「委员会决定将启动推迟…」
    在各自列里都能填满又不溢出。
    """
    s = " ".join((s or "").split())
    if not s:
        return ""
    budget = px_wide - 10          # 留一点内边距
    acc = 0.0
    for i, ch in enumerate(s):
        acc += font_px * (1.0 if ord(ch) < 128 else 2.0)
        if acc > budget:
            return s[:max(1, i - 1)].rstrip() + "…"
    return s


class Window:
    """设置 / 历史 共用的基础窗口。"""

    def __init__(self, master, colors, title, size):
        self.c = colors
        self.top = tk.Toplevel(master)
        self.top.title(title)
        self.top.geometry(size)
        self.top.configure(bg=colors["bg"])
        self.top.minsize(540, 420)
        self.top.protocol("WM_DELETE_WINDOW", self.close)
        self._center()

    def _center(self):
        self.top.update_idletasks()
        w = self.top.winfo_width() or 700
        h = self.top.winfo_height() or 520
        sw = self.top.winfo_screenwidth()
        sh = self.top.winfo_screenheight()
        # 垂直居中但保证整窗在屏内——顶部固定 1/3 会让高窗口下沿跑出屏幕
        y = max(0, min((sh - h) // 3, sh - h - 40))
        self.top.geometry("+%d+%d" % (max(0, (sw - w) // 2), y))

    def close(self):
        try:
            self.top.destroy()
        except Exception:
            pass

    def lbl(self, parent, text, size=9, color=None, bold=False, **kw):
        c = self.c
        # tk 字号必须是整数，9.5 这类会直接抛 TclError，统一取整
        size = int(round(float(size)))
        return tk.Label(parent, text=text, bg=kw.pop("bg", c["bg"]),
                        fg=color or c["fg"],
                        font=(FONT, size, "bold" if bold else "normal"), **kw)

    def btn(self, parent, text, cb, primary=False):
        c = self.c
        b = tk.Label(parent,
                     text=text,
                     bg=c["accent"] if primary else c["chip"],
                     fg="#FFFFFF" if primary else c["chip_fg"],
                     font=(FONT, 9), cursor="hand2",
                     padx=14, pady=6)
        b.bind("<Button-1>", lambda e: cb())
        return b


class SettingsWindow(Window):
    """设置面板。

    布局约定：每一项都是 `_row()` 返回的一整行——左边是标题与说明，
    右边固定宽度的控件槽。控件一律 pack 进那个槽里，
    这样无论加多少行都不会互相挤压。
    """

    def __init__(self, master, colors, cfg, on_save=None, on_changed=None):
        super().__init__(master, colors, "划词翻译 · 设置", "780x660")
        self.cfg = cfg
        self.on_save = on_save
        self.on_changed = on_changed
        self._ctrl_w = 368          # 右侧控件槽宽度（放得下 尺寸+px+步数+模糊 一整排）
        self._build()
        # 内容都建完才知道需要多高——够就撑到内容高度，不够就让滚动条接手。
        self.top.update_idletasks()
        self._fit_height()

    def _fit_height(self):
        """按内容实际高度调整窗口，别让小屏用户一进来就滚。

        高度上限按「屏幕高 - 标题栏 - 留白」算，不能带上当前 y——
        否则窗口一开始被放在 1/3 处，上限就先被扣掉一截，
        永远撑不到内容高度，右边那条滚动条也就永远收不掉。
        """
        try:
            need = self._inner.winfo_reqheight() + 178   # 头部 + 分隔线 + 底部按钮
            self.top.update_idletasks()
            sh = self.top.winfo_screenheight()
            # 上限要扣掉任务栏：屏幕 1080 时 sh-90=990，正好压在任务栏上，
            # 底部的「完成」按钮会被遮住一半。多留 110 才稳。
            h = max(460, min(need, sh - 110))
            self.top.geometry("%dx%d" % (self.top.winfo_width() or 720, h))
            self.top.minsize(600, min(460, h))
            self._center()          # 撑高后重新摆位置，保证整窗在屏内
            self.top.update_idletasks()
        except Exception:
            pass

    # ---------------------------------------------------------------- 布局原语

    def _section(self, parent, title, desc=""):
        c = self.c
        wrap = tk.Frame(parent, bg=c["bg"])
        wrap.pack(fill="x", pady=(0, 13))
        self.lbl(wrap, title, size=10, bold=True).pack(anchor="w")
        if desc:
            self.lbl(wrap, desc, size=8, color=c["fg_faint"]).pack(
                anchor="w", pady=(1, 0))
        body = tk.Frame(wrap, bg=c["bg"])
        body.pack(fill="x", pady=(7, 0))
        return body

    def _settings_scroll(self, sb, first, last):
        """设置页滚动条：只在需要时出现。"""
        try:
            need = float(first) > 0.0 or float(last) < 1.0
        except (TypeError, ValueError):
            need = True
        if need:
            if not getattr(self, "_set_sb_on", False):
                sb.pack(side="right", fill="y", before=self._set_canvas)
                self._set_sb_on = True
            sb.set(first, last)
        elif getattr(self, "_set_sb_on", False):
            sb.pack_forget()
            self._set_sb_on = False

    def _slider(self, parent, var, lo, hi, on_change, width=170):
        """自绘横向滑块。

        tk.Scale 是原生外观，单独一个「13」浮在灰条上面，
        跟整套扁平控件完全不是一个画风，所以自己画。
        """
        c = self.c
        box = tk.Frame(parent, bg=c["bg"])
        box.pack()
        val_lbl = self.lbl(box, str(var.get()), size=9, color=c["accent"], bold=True)
        val_lbl.pack(side="left", padx=(0, 10))
        cv = tk.Canvas(box, width=width, height=22, bg=c["bg"],
                       highlightthickness=0, bd=0, cursor="hand2")
        cv.pack(side="left")

        def redraw():
            cv.delete("all")
            cy = 11
            cv.create_line(6, cy, width - 6, cy, fill=c["border"], width=4,
                           capstyle="round")
            t = (var.get() - lo) / float(hi - lo)
            kx = 6 + t * (width - 12)
            cv.create_line(6, cy, kx, cy, fill=c["accent"], width=4,
                           capstyle="round")
            cv.create_oval(kx - 6, cy - 6, kx + 6, cy + 6,
                           fill="#FFFFFF", outline=c["accent"], width=2)
            val_lbl.configure(text=str(var.get()))

        def on_drag(e):
            t = min(1.0, max(0.0, (e.x - 6) / float(width - 12)))
            v = int(round(lo + t * (hi - lo)))
            if v != var.get():
                var.set(v)
                redraw()
                on_change(v)

        cv.bind("<Button-1>", on_drag)
        cv.bind("<B1-Motion>", on_drag)
        redraw()
        return cv

    def _number(self, parent, var, lo, hi, on_change, width=7, step_by=None):
        """数字输入 + 上下两个自绘小箭头（替代原生 Spinbox）。

        默认 side="left" 并排，同一行放两个才不会叠起来；
        步长默认按量程的 1/20 走，别再写死 200——步数那种 4~60 的量程
        写死 200 的话点一下直接冲上限，箭头就等于废了。
        """
        c = self.c
        if step_by is None:
            step_by = max(1, int(round((hi - lo) / 20.0)) or 1)
        box = tk.Frame(parent, bg=c["chip"])
        box.pack(side="left", padx=(0, 6))
        e = tk.Entry(box, textvariable=var, width=width, font=(FONT, 9),
                     bg=c["chip"], fg=c["fg"], bd=0, relief="flat",
                     insertbackground=c["fg"], justify="center")
        e.pack(side="left", ipady=4, padx=(8, 2))
        col = tk.Frame(box, bg=c["chip"])
        col.pack(side="left", padx=(0, 3), pady=2)

        def step(d):
            try:
                v = int(var.get())
            except Exception:
                v = lo
            v = max(lo, min(hi, v + d * step_by))
            var.set(v)
            on_change(v)

        for txt, d in (("▲", 1), ("▼", -1)):
            b = tk.Label(col, text=txt, bg=c["chip"], fg=c["fg_faint"],
                         font=(FONT, 6), cursor="hand2", padx=2, pady=0)
            b.pack()
            b.bind("<Button-1>", lambda ev, dd=d: step(dd))
            b.bind("<Enter>", lambda ev, w=b: w.configure(fg=c["accent"]))
            b.bind("<Leave>", lambda ev, w=b: w.configure(fg=c["fg_faint"]))

        def commit(_=None):
            try:
                v = max(lo, min(hi, int(var.get())))
            except Exception:
                v = lo
            var.set(v)
            on_change(v)

        e.bind("<FocusOut>", commit)
        e.bind("<Return>", commit)
        return e

    def _row(self, parent, label, hint=""):
        """一整行：左标题+说明，右控件槽。返回控件槽。

        顺序很重要：左边先 pack，右边后 pack，
        否则右侧槽会吃掉整行宽度，把左边的标题挤没。
        """
        c = self.c
        r = tk.Frame(parent, bg=c["bg"])
        r.pack(fill="x", pady=(0, 9))

        left = tk.Frame(r, bg=c["bg"])
        left.pack(side="left", fill="x", expand=True)
        self.lbl(left, label, size=9).pack(anchor="w")
        if hint:
            self.lbl(left, hint, size=8, color=c["fg_faint"],
                     wraplength=320, justify="left").pack(anchor="w",
                                                          pady=(1, 0))

        slot = tk.Frame(r, bg=c["bg"])
        slot.pack(side="right", anchor="e")
        return slot

    def _radios(self, slot, options, current, on_pick):
        """横排单选。自绘圆点——tk 原生 Radiobutton 是原生外观，
        跟整套扁平配色打架，而且宽度不可控。"""
        c = self.c
        var = tk.StringVar(value=current)
        box = tk.Frame(slot, bg=c["bg"])
        box.pack()
        dots = {}

        def refresh():
            for v, (dot, lab) in dots.items():
                on = (var.get() == v)
                dot.configure(text="●" if on else "○",
                              fg=c["accent"] if on else c["fg_faint"])
                lab.configure(fg=c["fg"] if on else c["fg_sub"])

        def pick(v):
            var.set(v)
            refresh()
            on_pick(v)

        for val, text, hint in options:
            f = tk.Frame(box, bg=c["bg"], cursor="hand2")
            f.pack(side="left", padx=(0, 16))

            row = tk.Frame(f, bg=c["bg"], cursor="hand2")
            row.pack(anchor="w")
            dot = tk.Label(row, text="○", bg=c["bg"], fg=c["fg_faint"],
                           font=(FONT, 10), cursor="hand2", padx=0)
            dot.pack(side="left")
            lab = tk.Label(row, text=text, bg=c["bg"], fg=c["fg_sub"],
                           font=(FONT, 9), cursor="hand2", padx=3)
            lab.pack(side="left")
            if hint:
                self.lbl(f, hint, size=7.5, color=c["fg_faint"]).pack(
                    anchor="w", padx=(19, 0))

            dots[val] = (dot, lab)
            for w in (f, row, dot, lab):
                w.bind("<Button-1>", lambda e, v=val: pick(v))

        refresh()
        return var

    def _menu(self, parent, var, items, command=None, side="left", width=13):
        """下拉选择。OptionMenu 的 command 只能构造时给。

        width 是字符数。模型名/底模文件名动辄二十几个字符，
        默认 13 会把名字两头都截掉，看着像乱码，遇到长名要显式放宽。
        """
        c = self.c
        if command:
            om = tk.OptionMenu(parent, var, *items, command=command)
        else:
            om = tk.OptionMenu(parent, var, *items)
        om.configure(bg=c["chip"], fg=c["chip_fg"], activebackground=c["hover"],
                     activeforeground=c["fg"], font=(FONT, 9), bd=0,
                     highlightthickness=0, width=width, cursor="hand2")
        om["menu"].configure(bg=c["bg"], fg=c["fg"], font=(FONT, 9), bd=0,
                             activebackground=c["accent_soft"],
                             activeforeground=c["fg"])
        om.pack(side=side)
        return om

    # ---------------------------------------------------------------- 构建

    def _build(self):
        c, cfg = self.c, self.cfg

        head = tk.Frame(self.top, bg=c["bg"])
        head.pack(fill="x", padx=26, pady=(20, 4))
        self.lbl(head, "划词翻译", size=16, bold=True).pack(anchor="w")
        self.lbl(head, "选中文字即翻译 · 全局可用 · 数据只存本机",
                 size=9, color=c["fg_sub"]).pack(anchor="w", pady=(3, 0))

        tk.Frame(self.top, bg=c["border"], height=1).pack(
            fill="x", padx=26, pady=(14, 0))

        # 底部按钮先 pack，避免被滚动区挤掉
        foot = tk.Frame(self.top, bg=c["bg"])
        foot.pack(side="bottom", fill="x", padx=26, pady=14)
        self.status = self.lbl(foot, "", size=8.5, color=c["fg_sub"])
        self.status.pack(side="left")
        self.btn(foot, "关闭", self.close).pack(side="right")
        self.btn(foot, "完成", self._done, primary=True).pack(
            side="right", padx=(0, 8))
        tk.Frame(self.top, bg=c["border"], height=1).pack(
            side="bottom", fill="x", padx=26)

        # 滚动区
        holder = tk.Frame(self.top, bg=c["bg"])
        holder.pack(fill="both", expand=True, padx=(26, 20), pady=(12, 0))

        canvas = tk.Canvas(holder, bg=c["bg"], highlightthickness=0, bd=0)
        inner = tk.Frame(canvas, bg=c["bg"])
        self._inner = inner
        canvas.create_window((0, 0), window=inner, anchor="nw", tags="w")

        # 滚动条：配色跟主题走，且内容不满一屏就收起来，
        # 否则右侧常挂一条灰带，看着像界面没画完。
        st = ttk.Style(self.top)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure("Set.Vertical.TScrollbar",
                     background=c["chip"], troughcolor=c["bg"],
                     bordercolor=c["bg"], darkcolor=c["chip"],
                     lightcolor=c["chip"], gripcount=0,
                     relief="flat", borderwidth=0)
        st.map("Set.Vertical.TScrollbar",
               background=[("active", c["hover"])])
        st.layout("Set.Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])

        sb = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview,
                           style="Set.Vertical.TScrollbar")
        canvas.configure(yscrollcommand=lambda f, l: self._settings_scroll(sb, f, l))
        canvas.pack(side="left", fill="both", expand=True)
        self._set_sb = sb
        self._set_canvas = canvas
        self._set_sb_on = False

        inner.bind("<Configure>",
                   lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",
                    lambda e: canvas.itemconfigure("w", width=e.width))

        def _wheel(e):
            if inner.winfo_reqheight() > canvas.winfo_height():
                canvas.yview_scroll(-1 * (e.delta // 120), "units")
        canvas.bind_all("<MouseWheel>", _wheel)

        # ---------------- 翻译引擎
        b = self._section(inner, "翻译引擎",
                          "在线快、质量高；离线断网可用，需先下载语言包")
        self._radios(self._row(b, "运行模式"),
                     [("online", "在线", "免费接口"),
                      ("offline", "离线", "断网可用"),
                      ("auto", "自动", "失败转离线")],
                     cfg["engine"],
                     lambda v: self._set("engine", v))

        avail = E.installed_pairs()
        if avail:
            status, col = ("● 已装 %d 个语言对：%s" % (len(avail), "、".join(avail[:6])),
                           c["fg_sub"])
        elif not E.offline_available():
            status, col = ("○ 离线引擎未安装 —— 这个 exe 精简过，离线引擎没打进去；"
                           "想用离线翻译请用源码版跑 install_offline.py",
                           c["fg_faint"])
        else:
            status, col = ("○ 离线引擎已装，但还没有语言包"
                           "（中英各要一个包，一个来回约 150 MB）",
                           c["fg_faint"])
        # 单独一条底纹提示，别让它像漏排的小字挂在单选项下面
        note = tk.Frame(b, bg=c["bg_soft"])
        note.pack(fill="x", pady=(0, 2))
        inner_note = tk.Frame(note, bg=c["bg_soft"])
        inner_note.pack(fill="x", padx=10, pady=7)
        self.lbl(inner_note, status, size=8, color=col, bg=c["bg_soft"],
                 wraplength=520, justify="left").pack(anchor="w")

        # 没有语言包时，直接给个下载按钮——不然用户得自己开命令行跑脚本，
        # 一个双击就能用的 exe 不该有这种门槛。
        if E.offline_available() and not avail:
            bar = tk.Frame(inner_note, bg=c["bg_soft"])
            bar.pack(fill="x", pady=(6, 0))
            dl_status = tk.StringVar(value="")
            btn = tk.Label(bar, text="下载中英语言包", bg=c["accent"], fg="#fff",
                           font=(FONT, 8), padx=10, pady=4, cursor="hand2")
            btn.pack(side="left")

            def _do_install():
                btn.configure(state="disabled", bg=c["fg_faint"])
                dl_status.set("准备中…")

                def work():
                    # 这个函数跑在工作线程里，碰 Tk 控件必须调回主线程，
                    # 直接改会偶发 TclError 或者界面卡死。
                    def stage(t):
                        try:
                            self.top.after(0, lambda: dl_status.set(t))
                        except Exception:
                            pass
                    ok1, m1 = E.install_package("zh", "en", stage)
                    ok2, m2 = E.install_package("en", "zh", stage)
                    msg = m2 if ok2 else (m1 if not ok1 else m2)

                    def done():
                        dl_status.set(msg)
                        btn.configure(text="重新检测", state="normal",
                                      bg=c["accent"])
                    try:
                        self.top.after(0, done)
                    except Exception:
                        pass

                import threading as _th
                _th.Thread(target=work, daemon=True).start()

            btn.bind("<Button-1>", lambda e: _do_install())
            # tk 不允许 text 和 textvariable 同时给，这里交给 textvariable 驱动
            tk.Label(bar, bg=c["bg_soft"], fg=c["fg_sub"],
                     font=(FONT, 8), textvariable=dl_status,
                     wraplength=420, justify="left").pack(side="left",
                                                          padx=(10, 0))

        # ---------------- 语言
        b = self._section(inner, "语言", "托盘菜单里也能随时切换")

        code_by_name = {n: cd for cd, n, _, _ in L.LANGUAGES}
        self.src_var = tk.StringVar(value=L.name(cfg["src_lang"]))
        self.dst_var = tk.StringVar(value=L.name(cfg["dst_lang"]))

        slot = self._row(b, "源语言 → 目标语言", "源语言选「自动检测」最省事")
        pair = tk.Frame(slot, bg=c["bg"])
        pair.pack()

        def on_src(v):
            self._set("src_lang", code_by_name.get(v, "auto"))

        def on_dst(v):
            self._set("dst_lang", code_by_name.get(v, "zh-CN"))

        om1 = self._menu(pair, self.src_var,
                         [n for _, n, _, _ in L.LANGUAGES], command=on_src)
        self.lbl(pair, "→", size=11, color=c["fg_sub"]).pack(side="left", padx=8)
        om2 = self._menu(pair, self.dst_var,
                         [n for _, n in L.TARGET_CHOICES], command=on_dst)

        # ---------------- 触发
        b = self._section(inner, "触发方式", "快捷键最克制，复制大段文字时不会误触")
        self._radios(self._row(b, "怎么翻"),
                     [("select", "选中即翻", "松手就出结果"),
                      ("hotkey", "快捷键", "选中后按键")],
                     cfg["trigger"],
                     lambda v: self._set("trigger", v))

        slot = self._row(b, "呼出快捷键", "格式如 alt+t、ctrl+shift+d，改完自动生效")
        self.hk_var = tk.StringVar(value=(cfg["hotkey"] or "alt+t").upper())
        e = tk.Entry(slot, textvariable=self.hk_var, width=14, font=(FONT, 9),
                     bg=c["bg_soft"], fg=c["fg"], bd=0, relief="flat",
                     insertbackground=c["fg"], justify="center")
        e.pack(side="right", ipady=4)
        e.bind("<FocusOut>", lambda ev: self._set("hotkey", self.hk_var.get().lower()))
        e.bind("<Return>", lambda ev: self._set("hotkey", self.hk_var.get().lower()))

        # 截图热键要单独一条：工具栏只在选中文字后才弹，
        # 想截一张纯图片（网页配图、聊天里的图）根本没有入口。
        slot = self._row(b, "截图快捷键",
                         "随时按都能开截图；纯图片不选中文字时靠这个")
        self.sk_var = tk.StringVar(
            value=(cfg["shot_hotkey"] or "alt+s").upper())
        e2 = tk.Entry(slot, textvariable=self.sk_var, width=14, font=(FONT, 9),
                      bg=c["bg_soft"], fg=c["fg"], bd=0, relief="flat",
                      insertbackground=c["fg"], justify="center")
        e2.pack(side="right", ipady=4)
        e2.bind("<FocusOut>",
                lambda ev: self._set("shot_hotkey", self.sk_var.get().lower()))
        e2.bind("<Return>",
                lambda ev: self._set("shot_hotkey", self.sk_var.get().lower()))

        # ---------------- 开机自启
        # 放在「触发方式」后面：它回答的是"这程序什么时候在"，
        # 跟"怎么触发"是同一个层次的问题。
        b = self._section(inner, "开机自启",
                          "登录 Windows 后自动启动，鼠标划词一直可用")
        self._radios(self._row(b, "开机自启",
                               "关掉后每次开机都要手动打开才生效"),
                     [("on", "开启", "推荐"),
                      ("off", "关闭", "需要时手动开")],
                     "on" if cfg["autostart"] else "off",
                     lambda v: self._set("autostart", v == "on"))

        note = tk.Frame(b, bg=c["bg_soft"])
        note.pack(fill="x", pady=(0, 2))
        self.auto_status = self.lbl(note, self._autostart_note(),
                                    size=8, color=c["fg_faint"],
                                    bg=c["bg_soft"], wraplength=560,
                                    justify="left")
        self.auto_status.pack(anchor="w", padx=10, pady=7)

        # ---------------- 工具栏
        b = self._section(inner, "划词工具栏",
                          "选中后先出一条动作条：翻译 / 搜索 / 复制 / 朗读 / 解释 / 截图")
        self._radios(self._row(b, "弹出工具栏",
                               "关掉就退回老习惯：选中直接出译文"),
                     [("on", "开启", "选中先出工具栏"),
                      ("off", "关闭", "选中直接翻译")],
                     "on" if cfg["toolbar_enabled"] else "off",
                     lambda v: self._set("toolbar_enabled", v == "on"))

        self.search_var = tk.StringVar(
            value=dict((k, n) for k, n, _ in S.ENGINES).get(
                cfg["search_engine"], "百度"))
        slot = self._row(b, "搜索用哪个引擎", "点「搜索」时用系统默认浏览器打开")
        self._menu(slot, self.search_var, [n for _, n, _ in S.ENGINES],
                   command=lambda v: self._set(
                       "search_engine",
                       {n: k for k, n, _ in S.ENGINES}.get(v, "baidu")),
                   side="right")

        # ---------------- 解释
        b = self._section(inner, "解释（大模型）",
                          "本地 LM Studio 或任何 OpenAI 兼容服务，改地址就能切")
        slot = self._row(b, "服务地址", "本地一般填 http://127.0.0.1:1234/v1")
        self.llm_url_var = tk.StringVar(value=cfg["llm_url"])
        e = tk.Entry(slot, textvariable=self.llm_url_var, width=32, font=(FONT, 9),
                     bg=c["bg_soft"], fg=c["fg"], bd=0, relief="flat",
                     insertbackground=c["fg"])
        e.pack(side="right", ipady=4)
        e.bind("<FocusOut>", lambda ev: self._set("llm_url", self.llm_url_var.get().strip()))
        e.bind("<Return>", lambda ev: self._set("llm_url", self.llm_url_var.get().strip()))

        slot = self._row(b, "模型", "点右边「读取」列服务里的模型")
        self.llm_model_var = tk.StringVar(value=cfg["llm_model"])
        self.llm_menu = self._menu(slot, self.llm_model_var,
                                   [cfg["llm_model"]] if cfg["llm_model"] else ["qwen3-14b"],
                                   command=lambda v: self._set("llm_model", v),
                                   side="right", width=20)
        self.btn(slot, "读取", self._probe_llm).pack(side="right", padx=(0, 6))

        slot = self._row(b, "API Key", "本地不用填；在线服务填自己的 key")
        self.llm_key_var = tk.StringVar(value=cfg["llm_key"])
        e = tk.Entry(slot, textvariable=self.llm_key_var, width=28, font=(FONT, 9),
                     bg=c["bg_soft"], fg=c["fg"], bd=0, relief="flat", show="•",
                     insertbackground=c["fg"])
        e.pack(side="right", ipady=4)
        e.bind("<FocusOut>", lambda ev: self._set("llm_key", self.llm_key_var.get().strip()))
        e.bind("<Return>", lambda ev: self._set("llm_key", self.llm_key_var.get().strip()))

        note = tk.Frame(b, bg=c["bg_soft"])
        note.pack(fill="x", pady=(0, 2))
        self.llm_status = self.lbl(note, "○ 点「读取」看看服务通不通",
                                   size=8, color=c["fg_faint"],
                                   bg=c["bg_soft"], wraplength=560,
                                   justify="left")
        self.llm_status.pack(anchor="w", padx=10, pady=7)

        # ---------------- 截图
        b = self._section(inner, "截图",
                          "工具栏上点「截图」，拖出框后自动复制到剪贴板")
        note = tk.Frame(b, bg=c["bg_soft"])
        note.pack(fill="x", pady=(0, 2))
        self.lbl(note,
                 "进入遮罩后按住左键拖出一块区域，松手即完成："
                 "画面裁好直接进剪贴板，去微信、Word、画图里 Ctrl+V 就能贴。"
                 "Esc 或右键取消。多显示器会把所有屏幕拼成一张来框。",
                 size=8, color=c["fg_faint"], bg=c["bg_soft"],
                 wraplength=560, justify="left").pack(anchor="w", padx=10,
                                                      pady=7)

        # ---------------- 不取词的程序
        # 这一节是给"选了没反应 / 反而把别的软件弄乱"准备的。
        # CAD 用户最需要：AutoCAD 里 Ctrl+C 是 COPYCLIP，命令执行中
        # 收到就等于取消，画线画一半就断。默认已经预置了 acad 系列，
        # 但别人用中望、浩辰、或者某个看图软件，得能自己加。
        b = self._section(inner, "不取词的程序",
                          "这些程序里拖鼠标不当划词，不会往它们身上发 Ctrl+C")
        slot = self._row(b, "程序名",
                         "一行一个，填 exe 名即可（如 acad.exe）。"
                         "画图、看图、游戏类建议都加上")
        self.skip_box = tk.Text(slot, width=24, height=5, font=(FONT, 8.5),
                                bg=c["bg_soft"], fg=c["fg"], bd=0,
                                relief="flat", insertbackground=c["fg"],
                                wrap="none")
        self.skip_box.pack(side="right")
        self.skip_box.insert("1.0", "\n".join(sorted(cfg["skip_exes"])))

        def commit_skip(_=None):
            raw = self.skip_box.get("1.0", "end")
            items = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            # 存进去前先标准化：用户填 "CAD"、"C:\..\ZWCAD.EXE" 都能认，
            # 统一成小写 exe 名，钩子那边直接精确比对。
            from .win32 import normalize_exe_list
            self._set("skip_exes", sorted(normalize_exe_list(items)))

        self.skip_box.bind("<FocusOut>", commit_skip)
        # Ctrl+Enter 提交，普通回车留给换行（这是多行框）
        self.skip_box.bind("<Control-Return>", commit_skip)

        note = tk.Frame(b, bg=c["bg_soft"])
        note.pack(fill="x", pady=(0, 2))
        self.lbl(note,
                 "改完点一下别处或按 Ctrl+Enter 生效，不用重启。"
                 "保留 acad.exe 这几项 —— 删掉它们，在 CAD 里画线又会"
                 "被打断。",
                 size=8, color=c["fg_faint"], bg=c["bg_soft"],
                 wraplength=560, justify="left").pack(anchor="w", padx=10,
                                                      pady=7)

        self.caret_var = tk.StringVar(
            value="on" if cfg["caret_gate"] else "off")
        self._radios(self._row(b, "额外保险",
                               "开启后连名单外的画图程序也不发 Ctrl+C；"
                               "代价是浏览器里划词可能失效"),
                     [("off", "关闭", "推荐"), ("on", "开启", "更保守")],
                     "on" if cfg["caret_gate"] else "off",
                     lambda v: self._set("caret_gate", v == "on"))

        # ---------------- 权限（管理员程序里读不到词的解药）
        # 这一节是给「在某些软件里划词没反应」准备的，最典型的是
        # WorkBuddy 这类以管理员身份安装、运行的桌面程序。
        # 原理：Windows 的 UIPI 规定低权限进程不能读高权限窗口的
        # 可访问性树，也不许往里发按键。所以不是 bug，是系统墙。
        b = self._section(inner, "权限",
                          "以管理员身份运行的程序（如 WorkBuddy）里取不到词，"
                          "是因为 Windows 不允许跨权限读取")
        try:
            from . import win32 as _W
            raised = _W.is_elevated()
            cur = _W.level_name(_W.self_level())
        except Exception:
            raised, cur = False, "未知"

        self.lbl(b, "当前权限：%s" % cur,
                 size=9, color=c["fg"], bg=c["bg_soft"]).pack(
            anchor="w", padx=10, pady=(4, 2))

        if raised:
            self.lbl(b,
                     "已经是管理员权限，管理员程序里的划词也能用。"
                     "开机自启已换成计划任务，开机不会弹 UAC。",
                     size=8, color=c["fg_faint"], bg=c["bg_soft"],
                     wraplength=560, justify="left").pack(
                anchor="w", padx=10, pady=(0, 7))
        else:
            self.lbl(b,
                     "现在是普通权限。在 WorkBuddy 这类管理员程序里划词会"
                     "取不到内容，浮窗会明确提示原因。\n"
                     "点下面的按钮重启成管理员后，才能在这些程序里取词"
                     "（会弹一次 UAC 确认）。",
                     size=8, color=c["fg_faint"], bg=c["bg_soft"],
                     wraplength=560, justify="left").pack(
                anchor="w", padx=10, pady=(0, 4))

            btn = tk.Button(b, text="以管理员身份重启",
                            font=(FONT, 8.5), bd=0, relief="flat",
                            bg=c["accent"], fg="#FFFFFF",
                            activebackground=c["accent"],
                            activeforeground="#FFFFFF",
                            cursor="hand2", padx=12, pady=4,
                            command=self._do_elevate)
            btn.pack(anchor="w", padx=10, pady=(0, 7))

        # ---------------- 外观
        b = self._section(inner, "外观")
        self._radios(self._row(b, "配色"),
                     [("light", "浅色", ""), ("dark", "深色", ""),
                      ("system", "跟随系统", "")],
                     cfg["theme"],
                     lambda v: self._set("theme", v))

        slot = self._row(b, "译文字号", "浮窗里译文的大小")
        self.size_var = tk.IntVar(value=int(cfg["font_size"]))
        self._slider(slot, self.size_var, 10, 20,
                     lambda v: self._set("font_size", int(v)))

        slot = self._row(b, "最大长度", "超过这么多字不翻，防误选整篇文章")
        self.max_var = tk.IntVar(value=int(cfg["max_chars"]))
        self._number(slot, self.max_var, 200, 20000,
                     lambda v: self._set("max_chars", int(v)))

        # ---------------- 数据
        b = self._section(inner, "数据", "全部记录只存在本机，不上传")
        from .config import data_dir
        slot = self._row(b, "存储位置")
        p = str(data_dir())
        shown = _clip(p, self._ctrl_w, font_px=6.2)
        # 路径要给全，装不下就让它换行，不要从右边硬切
        self.lbl(slot, shown, size=8, color=c["fg_faint"],
                 anchor="e", justify="right",
                 wraplength=self._ctrl_w).pack(side="right")

        acts = tk.Frame(b, bg=c["bg"])
        acts.pack(anchor="w", pady=(4, 0))
        for text, cb in (("导出历史 CSV", self._export),
                         ("清空历史", self._clear_hist),
                         ("打开数据目录", self._open_dir)):
            self.btn(acts, text, cb).pack(side="left", padx=(0, 8))

        tk.Frame(inner, bg=c["bg"], height=6).pack()

    # ---------------------------------------------------------------- 探测

    def _autostart_note(self):
        """给用户看注册表的真实状态，别只显示他自己点的那个选项。

        「勾了但没生效」是最难受的一种体验：用户以为好了，直到下次开机
        发现程序没起来。这里直接读注册表，把真实情况摊开。
        """
        try:
            from . import autostart
        except Exception:
            return "○ 无法读取开机自启状态"
        try:
            cur = autostart.read()
            if not cur:
                return "○ 当前未写入启动项 —— 下次开机不会自己起来"
            if autostart.is_enabled():
                return "● 已写入启动项，下次登录会自动启动"
            # 有值但路径对不上：通常是用户把 exe 挪过位置
            return ("△ 启动项指向的不是现在这个程序，开机不会生效。\n"
                    "  已存：%s\n"
                    "  现在：%s\n"
                    "  在托盘菜单里重新勾一次「开机自启」即可修正。"
                    % (cur, autostart.command()))
        except Exception as e:
            return "○ 读取失败：%s" % e

    def _probe_llm(self):
        """读服务里的模型列表。网络调用必须在子线程，否则窗口会假死。"""
        import threading
        url = self.llm_url_var.get().strip()
        key = self.llm_key_var.get().strip()
        self.llm_status.configure(text="读取中…", fg=self.c["fg_faint"])

        def work():
            lst = llm.models(url, key, timeout=4)
            self.top.after(0, lambda: self._apply_llm_probe(lst))

        threading.Thread(target=work, daemon=True).start()

    def _apply_llm_probe(self, lst):
        c = self.c
        if not lst:
            self.llm_status.configure(
                text="○ 连不上，或者服务里没加载模型。确认 LM Studio 的 "
                     "Local Server 已启动、地址填到 /v1",
                fg=c["err"])
            return
        m = self.llm_menu["menu"]
        m.delete(0, "end")
        for name in lst:
            m.add_command(label=name,
                          command=lambda n=name: (
                              self.llm_model_var.set(n),
                              self._set("llm_model", n)))
        cur = self.cfg["llm_model"]
        if cur not in lst:
            # 配置里的模型不在服务上，自动落到第一个可用的，省得用户白点一次
            self.llm_model_var.set(lst[0])
            self._set("llm_model", lst[0])
        self.llm_status.configure(
            text="● 已连上，可用模型 %d 个：%s" % (len(lst), "、".join(lst[:5])),
            fg=c["fg_sub"])

    # ---------------------------------------------------------------- 事件

    def _do_elevate(self):
        """设置页里的「以管理员身份重启」。

        跟托盘菜单那条走同一个入口。成功发起后本进程要退出（新实例
        会接管），所以先关掉设置窗口，别让用户看到半死的界面。
        """
        from tkinter import messagebox
        try:
            from . import elevate
        except Exception as e:
            messagebox.showerror("提权不可用", "%s" % e, parent=self.top)
            return

        if elevate.is_elevated():
            messagebox.showinfo("已经是管理员", "当前已经是管理员权限。",
                                parent=self.top)
            return

        ok, note = elevate.relaunch_elevated()
        if not ok:
            if "取消" in note:
                return          # 用户自己取消，不用弹框教育他
            messagebox.showerror("提权失败", note, parent=self.top)
            return

        self.close()
        # 给新实例一点时间落地，再退出，免得它启动时被自己判成"旧版本"
        try:
            self.top.after(300, lambda: self._quit_app())
        except Exception:
            pass

    def _quit_app(self):
        """让整个程序退出。Tk 的 root 属于 App，这里只能借 destroy 触发。"""
        try:
            import os
            self.top.quit()
            self.top.destroy()
        finally:
            os._exit(0)

    def _set(self, key, value):
        if self.cfg[key] == value:
            return
        self.cfg[key] = value
        self.cfg.save()
        if self.on_changed:
            self.on_changed(key, value)

    def _done(self):
        self._set("hotkey", self.hk_var.get().lower())
        self._set("shot_hotkey", self.sk_var.get().lower())
        self.cfg.save()
        if self.on_changed:
            self.on_changed("all", None)
        self.close()

    def _export(self):
        from tkinter import filedialog
        import time
        p = filedialog.asksaveasfilename(
            parent=self.top,
            defaultextension=".csv", filetypes=[("CSV", "*.csv")],
            initialfile="翻译历史-%s.csv" % time.strftime("%Y%m%d"))
        if p:
            ok = store.export_csv(p)
            self.status.configure(text="已导出" if ok else "导出失败")

    def _clear_hist(self):
        from tkinter import messagebox
        if messagebox.askyesno("清空历史", "确定清空全部翻译历史？此操作不可恢复。",
                               parent=self.top):
            store.clear_history()
            self.status.configure(text="历史已清空")

    def _open_dir(self):
        import os
        from .config import data_dir
        try:
            os.startfile(str(data_dir()))
        except Exception:
            self.status.configure(text="打不开目录")


class HistoryWindow(Window):
    def __init__(self, master, colors, on_pick=None):
        super().__init__(master, colors, "翻译历史", "640x580")
        self.c = colors
        self.on_pick = on_pick
        self._build()

    def _build(self):
        c = self.c
        head = tk.Frame(self.top, bg=c["bg"])
        head.pack(fill="x", padx=20, pady=(16, 10))
        self.lbl(head, "翻译历史", size=13, bold=True).pack(side="left")

        self.tabs = tk.Frame(head, bg=c["bg"])
        self.tabs.pack(side="right")
        self._tab_labels = {}

        # Listbox 的行高是 tk 的硬限制改不了，改用 Treeview（rowheight 可调）
        st = ttk.Style(self.top)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure("Hist.Treeview",
                     background=c["bg"], fieldbackground=c["bg"],
                     foreground=c["fg"], borderwidth=0, relief="flat",
                     font=(FONT, 10), rowheight=34)
        st.configure("Hist.Treeview.Heading",
                     background=c["bg_soft"], foreground=c["fg_sub"],
                     font=(FONT, 8), relief="flat", borderwidth=0)
        st.map("Hist.Treeview",
               background=[("selected", c["accent_soft"])],
               foreground=[("selected", c["fg"])])
        st.layout("Hist.Treeview", [("Hist.Treeview.treearea", {"sticky": "nswe"})])

        # 滚动条也得跟着配色，否则深色主题里挂一条刺眼的白条。
        # gripcount=0 去掉底下那几道虚线；arrows 也去掉，扁平风格不需要箭头。
        st.configure("Hist.Vertical.TScrollbar",
                     background=c["chip"], troughcolor=c["bg"],
                     bordercolor=c["bg"], darkcolor=c["chip"],
                     lightcolor=c["chip"], gripcount=0,
                     relief="flat", borderwidth=0)
        st.map("Hist.Vertical.TScrollbar",
               background=[("active", c["hover"]), ("pressed", c["accent_soft"])])
        st.layout("Hist.Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])

        wrap = tk.Frame(self.top, bg=c["bg"])
        wrap.pack(fill="both", expand=True, padx=20, pady=(0, 8))

        self.tree = ttk.Treeview(wrap, columns=("src", "dst", "pair"),
                                 show="headings", style="Hist.Treeview",
                                 selectmode="browse")
        self.tree.heading("src", text="原文", anchor="w")
        self.tree.heading("dst", text="译文", anchor="w")
        self.tree.heading("pair", text="语言", anchor="e")
        # 两列都 stretch、初始宽度相等，让它们按窗口宽度平分；
        # 语言列固定 132px（「英语→中文（简体）」差不多就这么宽，给窄了会吃掉右括号）。
        self.tree.column("src", width=220, minwidth=120, anchor="w", stretch=True)
        self.tree.column("dst", width=220, minwidth=120, anchor="w", stretch=True)
        self.tree.column("pair", width=132, minwidth=132, anchor="e", stretch=False)

        self.sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview,
                                style="Hist.Vertical.TScrollbar")
        # 滚动条不常驻：内容不满一屏就藏起来，否则滑块撑满整条、
        # 看起来像凭空多了一条粗色边。第一次布局后由 _on_yscroll 决定。
        # 注意 _sb_shown 必须先于 yscrollcommand 赋值——
        # configure 可能立刻回调一次，那时还没有这个属性。
        self._sb_shown = False
        self.tree.configure(yscrollcommand=self._on_yscroll)
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.after_idle(lambda: self._on_yscroll(*self.tree.yview()))

        det = tk.Frame(self.top, bg=c["bg_soft"])
        det.pack(fill="x", padx=20, pady=(0, 14), ipady=10)
        self.detail = tk.Label(det, text="点一条查看全文，双击重新翻译",
                               bg=c["bg_soft"], fg=c["fg_sub"],
                               font=(FONT, 9), wraplength=560,
                               justify="left", anchor="w")
        self.detail.pack(fill="x", padx=12)

        for text, mode in (("历史", "history"), ("收藏", "favorites")):
            b = tk.Label(self.tabs, text=text, bg=c["chip"], fg=c["fg_sub"],
                         font=(FONT, 9), cursor="hand2", padx=12, pady=3)
            b.pack(side="left", padx=(6, 0))
            b.bind("<Button-1>", lambda e, m=mode: self._switch(m))
            self._tab_labels[mode] = b

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-Button-1>", self._on_double)
        self._switch("history")
        # 布局完成后列宽才是最终值，这时按真实宽度重填一遍
        self.tree.after(60, self._fill_rows)

    def _switch(self, mode):
        c = self.c
        self.mode = mode
        for m, b in self._tab_labels.items():
            b.configure(bg=c["accent_soft"] if m == mode else c["chip"],
                        fg=c["accent"] if m == mode else c["fg_sub"])
        for iid in self.tree.get_children():
            self.tree.delete(iid)

        self.items = (store.recent_history(400) if mode == "history"
                      else store.favorites(400))
        self._iid_map = {}
        self._fill_rows()

        if not self.items:
            self.tree.insert("", "end", values=("还没有记录", "", ""))
        self.detail.configure(text="点一条查看全文，双击重新翻译", fg=c["fg_sub"])
        self.tree.after_idle(lambda: self._on_yscroll(*self.tree.yview()))

    def _fill_rows(self):
        """按当前真实列宽重填一遍。

        列是 stretch=True，实际宽度要等布局完成才准；
        刚建出来时 column("width") 还是设定值，按它截会截太短。
        """
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._iid_map = {}
        w_src = self.tree.column("src", "width")
        w_dst = self.tree.column("dst", "width")
        for idx, it in enumerate(self.items):
            src = _clip(it.get("src"), w_src)
            dst = _clip(it.get("dst"), w_dst)
            pair = "%s→%s" % (L.name(it.get("src_code", "")),
                              L.name(it.get("dst_code", "")))
            iid = self.tree.insert("", "end", values=(src, dst, pair))
            self._iid_map[iid] = idx

    def _on_yscroll(self, first, last):
        """内容在可视区内 -> 收起滚动条；超出 -> 才显示。"""
        try:
            need = float(first) > 0.0 or float(last) < 1.0
        except (TypeError, ValueError):
            need = True
        if need and not self._sb_shown:
            # tree 先 pack 且 expand，会吃掉整个 cavity；
            # 用 before 把滚动条插到 tree 前面，否则它宽度会被压成 0。
            self.sb.pack(side="right", fill="y", before=self.tree)
            self._sb_shown = True
        elif not need and self._sb_shown:
            self.sb.pack_forget()
            self._sb_shown = False
        if self._sb_shown:
            self.sb.set(first, last)

    def _selected_item(self):
        sel = self.tree.selection()
        if not sel:
            return None
        idx = self._iid_map.get(sel[0])
        if idx is None or idx >= len(self.items):
            return None
        return self.items[idx]

    def _on_select(self, event=None):
        it = self._selected_item()
        if not it:
            return
        self.detail.configure(
            text="%s\n\n%s" % (it.get("src", ""), it.get("dst", "")),
            fg=self.c["fg"])

    def _on_double(self, event=None):
        it = self._selected_item()
        if not it:
            return
        if self.on_pick:
            self.on_pick(it.get("src", ""))
        self.close()
