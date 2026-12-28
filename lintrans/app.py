# -*- coding: utf-8 -*-
"""程序入口：串起钩子、浮窗、托盘、设置。

设计要点
- 一切 UI 操作都在主线程（Tk 的事件循环），钩子/翻译线程只往队列里塞任务。
- 鼠标钩子识别"拖选"和"双击选词"，松手后取选中文字。
- 取字优先 UI Automation（不动剪贴板），失败才退 Ctrl+C 并还原剪贴板。
"""
import os
import queue
import sys
import threading
import time

from . import engine as E
from . import languages as L
from . import llm
from . import search as S
from . import speak as SP
from . import store
from . import theme as T
from . import win32 as W
from .config import CONFIG, app_dir
from .popup import Popup
from .toolbar import Toolbar

APP_NAME = "划词翻译"


def _say(text, lang="zh"):
    """简易朗读：用 PowerShell 的 SAPI，不需要额外依赖。"""
    try:
        import subprocess
        voices = {"zh": "Microsoft Huihui Desktop",
                  "en": "Microsoft Zira Desktop"}
        v = voices.get(lang.split("-")[0], "")
        esc = text.replace("'", "''")[:900]
        sel = ("$s.SelectVoice('%s');" % v) if v else ""
        script = ("Add-Type -AssemblyName System.Speech;"
                  "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                  "%s$s.Rate=0;$s.Speak('%s');" % (sel, esc))
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                          "-Command", script],
                         creationflags=0x08000000)
        return True
    except Exception:
        return False


class App:
    def __init__(self):
        W.enable_dpi_awareness()
        self.cfg = CONFIG
        self.colors = T.resolve(self.cfg["theme"], T.system_is_dark())

        import tkinter as tk
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)

        self.tasks = queue.Queue()
        self.busy = False
        self.last_text = ""
        self.last_at = 0.0
        self.last_pos = (0, 0)
        self.pending = None
        self._gen = 0
        self.tray = None
        self.settings_win = None
        self.history_win = None
        self.last_hist_key = ("", 0.0)
        # 权限不足提示的节流状态（见 _warn_uipi）
        self._uipi_last_exe = ""
        self._uipi_last_at = 0.0

        self.popup = Popup(
            self.root, self.colors, self.cfg,
            on_copy=self._copy,
            on_speak=self._speak,
            on_save=self._save,
            on_history=self._show_history,
            on_swap=self._retranslate,
            on_lang=self._retranslate,
            on_close=self._on_popup_closed,
            on_retry=self._retry)

        self.toolbar = Toolbar(
            self.root, self.colors, self.cfg,
            on_action=self._on_action,
            on_close=lambda: None)

        # 鼠标钩子要同时避开浮窗和工具栏，否则点工具栏本身会被当成"点了别处"
        # on_outside_down：左键在别处按下 = 用户在取消选区/开始新框选，
        # 这时候工具栏必须立刻走人。原来只有「拖≥6px」和「双击」两种
        # 动作会被上报，单击被钩子直接丢弃，于是这条工具栏一旦弹出就
        # 只能靠"点它自己的按钮"收掉，看着就像卡在屏幕上不消失。
        #
        # skip_exes：CAD / 画图这类程序里没有"可选的文字"，钩子却会把它
        # 当划词，取词失败后往对方进程注入 Ctrl+C。AutoCAD 的 Ctrl+C 是
        # COPYCLIP，命令执行中收到就等于取消 —— 用户看到的是「画线画
        # 一段就被打断」。名单里的程序整条链路都不启动。
        self.watcher = W.MouseWatcher(
            self._on_mouse,
            ignore_rect_getter=self._ignore_rects,
            on_outside_down=self._on_outside_down,
            skip_exes=self.cfg["skip_exes"])
        ok = self.watcher.start()
        print("[init] 鼠标钩子:%s" % ("启动" if ok else "失败"))
        print("[init] 不取词的程序:%s" % (
            "、".join(sorted(self.watcher.skip_exes)) or "(空)"))
        # 钩子线程不能碰 Tk，矩形的第一份快照由主线程先推过去。
        self._push_ignore_rects()

        self.hotkey = W.HotkeyListener(self._on_hotkey)
        # 截图热键单独一个监听器：它跟划词那条链路没有任何关系，
        # 不能共用 —— 共用就得在回调里判断"这次是翻译还是截图"，
        # 而且 alt+s 一旦和 alt+t 抢同一个 RegisterHotKey(id) 会互相踢掉。
        self.shot_hotkey = W.HotkeyListener(self._on_shot_hotkey)
        self._apply_hotkey()

        self.root.after(40, self._pump)
        self._make_tray()

        # 开机自启：配置说该开就写注册表，该关就删。
        # 放 after(300) 而不是这里直接做 —— 注册表操作虽快，但启动路径上
        # 每一毫秒都是用户能感知的冷启动时间，把它挪到界面起来之后更稳。
        # 延后还有个好处：万一写注册表失败，窗口已经出来了，toast 能显示。
        self.root.after(300, self._sync_autostart)

        # 启动时顶掉了旧实例，明确告诉用户一声。
        # 不然他会以为"更新了但旧版还开着"，实际上两个进程只在后台
        # 互相抢钩子和剪贴板，界面上完全看不出来。
        n = getattr(App, "_replaced", 0)
        if n:
            self.root.after(900, lambda: self._toast(
                "已更新：已接管 %d 个旧实例，请不要再打开旧版本的 exe" % n))
            App._replaced = 0

        if not self.cfg["first_run_done"]:
            self.cfg["first_run_done"] = True
            self.cfg.save()
            self.root.after(600, self._show_settings)

    # ------------------------------------------------------------ 事件泵

    def _pump(self):
        try:
            for _ in range(12):
                fn = self.tasks.get_nowait()
                try:
                    fn()
                except Exception as e:
                    print("[task] %s: %s" % (type(e).__name__, e))
        except queue.Empty:
            pass
        # 工具栏/浮窗可能刚被移动、刚被弹出来，矩形会变。钩子线程不能碰
        # Tk，所以在这条主线程循环里顺手把最新矩形推过去。40ms 一次，
        # 比在 show/hide 各插一处更不容易漏（拖窗口、改主题、切屏都会变）。
        self._push_ignore_rects()
        self.root.after(40, self._pump)

    def _push_ignore_rects(self):
        """主线程算好矩形，塞给钩子线程读。失败就算了，别让泵挂掉。"""
        try:
            rects = self._ignore_rects()
        except Exception:
            rects = []
        try:
            self.watcher.set_ignore_rects(rects)
        except Exception:
            pass

    # ------------------------------------------------------------ 开机自启

    def _sync_autostart(self):
        """让注册表反映配置里的 autostart。

        为什么每次启动都同步一遍，而不是只在用户勾选时写：
        用户很可能把 exe 从 dist\\ 挪到别处，注册表里那条就指向旧路径了 ——
        开关显示"已开启"、开机却什么都不发生。每次启动顺手校正一次，
        这个坑就永远不出现。
        """
        try:
            from . import autostart
        except Exception as e:
            print("[autostart] 模块不可用: %s" % e)
            return
        try:
            ok, note = autostart.sync_elevated(bool(self.cfg["autostart"]))
        except Exception as e:
            print("[autostart] 同步失败: %s" % e)
            return
        want = "开" if self.cfg["autostart"] else "关"
        print("[autostart] 目标=%s 结果=%s %s" % (want, "成功" if ok else "失败",
                                                  note if not ok else ""))
        if not ok:
            # 写不进去（企业策略锁了 Run 键之类）必须让用户知道，
            # 不然他以为开了，下次开机发现没有，又得来问一遍。
            self._toast("开机自启没能设置成功：%s" % note)

    def _toggle_autostart(self):
        """托盘菜单里勾选/取消。配置和注册表一起改，任一步失败就回滚。"""
        try:
            from . import autostart
        except Exception as e:
            self._toast("开机自启不可用：%s" % e)
            return

        want = not bool(self.cfg["autostart"])
        # 走 sync_elevated：提权态写计划任务、普通态写 Run 键，
        # 并且顺手清掉另一种，避免开机起两个。
        ok, note = autostart.sync_elevated(want)
        # 计划任务建不出来时 note 里带着原因，但可能已经退回了 Run 键
        # （能自启、只是没提权）。这种情况不算彻底失败，要如实说清楚。
        if not ok and "退回普通自启" not in note:
            self._toast("设置失败：%s" % note)
            return

        self.cfg["autostart"] = want
        self.cfg.save()
        self._sync_tray_menu()
        mode = autostart.current_mode()
        label = {"elevated": "提权自启", "run": "普通自启",
                 "off": "关闭", "stale": "两种都开着"}.get(mode, mode)
        self._toast("开机自启已%s（%s）" % ("开启" if want else "关闭", label))
        print("[autostart] 手动 → %s %s" % ("开" if want else "关", note))

    def _relaunch_elevated(self):
        """以管理员身份重启自己。

        成功发起后必须让本进程退出：新实例启动时会 takeover 掉旧进程，
        但中间这段空档里两个进程各挂一个全局钩子，点起来会双响。
        主动退更干净。
        """
        try:
            from . import elevate
        except Exception as e:
            self._toast("提权模块不可用：%s" % e)
            return

        if elevate.is_elevated():
            self._toast("已经是管理员权限了")
            return

        ok, note = elevate.relaunch_elevated()
        if not ok:
            # 用户点"否"也是这个分支。别报成错误，如实告诉他后果就行。
            if "取消" in note:
                self._toast("已取消。管理员程序的窗口里仍然读不到文字。")
            else:
                self._toast("提权失败：%s" % note, err=True)
            return

        print("[elevate] %s" % note)
        # 给新实例一点时间落地，再退，避免它启动时被自己判成"更新版本"
        self.root.after(300, self.quit)

    def post(self, fn):
        self.tasks.put(fn)

    # ------------------------------------------------------------ 钩子回调（子线程）

    def _on_mouse(self, x, y, kind):
        if self.cfg["trigger"] != "select":
            return
        if time.time() < getattr(self, "_mute_until", 0):
            return
        self.post(lambda: self._handle_mouse(x, y, kind))

    def _on_hotkey(self):
        self.post(self._handle_hotkey)

    def _on_shot_hotkey(self):
        """截图热键。直接开遮罩，跟"有没有选中文字"无关。"""
        self.post(self._shot)

    def _on_outside_down(self, x, y):
        """左键在工具栏外按下了（钩子线程）。只把坐标丢回主线程。

        在钩子线程里碰 Tk（winfo_x / rects）会踩到"不能跨线程用 Tk"的红线，
        所以判断全部推到主线程做。
        """
        self.post(lambda: self._handle_outside_down(x, y))

    def _handle_outside_down(self, x, y):
        """主线程：这次按下算不算"点别处"。算的话把工具栏和浮窗一起收掉。

        原来的实现有两个洞，都是「工具条能收、译文收不掉」：

        ① 第一行 `if not self.toolbar.visible: return` —— 工具栏早退了，
           后面根本不会执行。而点「翻译」之后工具栏本来就收了，于是
           每次点别处都从这行直接走掉，浮窗一动不动。
        ② 整个函数只调 `self.toolbar.hide()`，压根没有关浮窗的代码。

        为什么这个洞特别难受：浮窗是 topmost + set_no_activate（点它不抢
        焦点，不然点一下就抢走你正在用的窗口），代价是 **键盘焦点永远不在
        它身上，Esc 根本传不进来**（popup 里那句 `bind("<Escape>")` 事实上
        是死代码）。于是用户唯一的出路只剩右上角那个 14px 的 ✕ —— 译文
        就那么一直挂在屏幕中间，盖着微信/浏览器不放。

        三种情况仍然不收：
          - 落在工具栏自己身上（那是要点按钮）
          - 落在浮窗身上（滚译文、点复制/朗读/语言芯片）
          - 落在它们外包围盒的内部空隙（外扩 PAD 免得边缘抖动）
        语言下拉开着时也先不动它：那一下点击八成是"我要选目标语言"，
        把浮窗整个抽走就白点了。点在下拉外面则只收起下拉。
        """
        # 下拉开着：先只处理下拉，别顺手把浮窗带走
        dd = self.popup.dropdown
        if dd is not None and not getattr(dd, "closed", False):
            try:
                r = dd.rect()
                inside = bool(r) and r[0] <= x <= r[2] and r[1] <= y <= r[3]
            except Exception:
                inside = False
            if not inside:
                self.popup.hide_dropdown()
            return

        try:
            if self._ignored(x, y):
                return
        except Exception:
            pass

        if self.toolbar.visible:
            self.toolbar.hide()
        if self.popup.visible:
            self.popup.hide()

        # 收完立刻把新矩形推给钩子线程，别等泵里的 40ms。
        # 这 40ms 里钩子手里还是旧快照（浮窗矩形仍在），用户手快一点
        # 直接在刚腾开的位置划词，就会被判成"点在浮窗身上"而忽略 ——
        # 表现又是「划了没反应」，跟他报的毛病一模一样。宁可多推一次。
        self._push_ignore_rects()

    def _ignored(self, x, y):
        """(x, y) 是否落在工具栏/浮窗的矩形里。命中就不算"点别处"。"""
        for rect in self._ignore_rects():
            try:
                l, t, r, b = rect
                if l <= x <= r and t <= y <= b:
                    return True
            except Exception:
                continue
        return False

    # ------------------------------------------------------------ 主线程处理

    def _handle_mouse(self, x, y, kind):
        # 双击选词时，系统已经选好了词；稍等一下让选区稳定
        self.root.after(50 if kind == "dblclick" else 10,
                        lambda: self._grab_text(x, y, kind))

    def _handle_hotkey(self):
        if self.toolbar.visible:
            self.toolbar.hide()
            return
        if self.popup.visible and not self.popup.dropdown:
            self.popup.hide()
            return
        x, y = W.get_cursor_pos()
        self._grab_text(x, y, "hotkey", force=True)

    def _ignore_rects(self):
        """钩子要跳过的区域：浮窗 + 工具栏 + 语言下拉。"""
        out = list(self.popup.rects())
        out.extend(self.toolbar.rects())
        return out

    def _grab_text(self, x, y, kind, force=False):
        self._mute(0.45)
        title = W.foreground_title()
        # caret_gate 是可选加固（默认关）。它挡的是"名单里没写到的画图程序"：
        # 剪贴板兜底要发 Ctrl+C，先问一句 GUI 线程有没有文本光标，没有就不发。
        # 为什么不默认开：Chrome / Edge 的光标是 Blink 自绘的，
        # hwndCaret 常为 0，一开网页划词就整个哑掉。主闸还是 skip_exes。
        # 快捷键那条（force）也不走这个门禁：用户主动按键就是要翻。
        require_caret = bool(self.cfg["caret_gate"]) and not force

        def work():
            # 快照要趁早拍：越晚越可能被别人（截图工具、剪贴板管理器）
            # 抢先改写，那拍到的就不是"取词前"的状态了。
            # 拍不到（被占用）就给 None，selected_text 会因此拒绝取词，
            # 不至于因为一份错的快照去清空剪贴板。
            snap = W.clipboard_snapshot()
            text, how = W.selected_text(x, y, allow_clipboard=True,
                                        snapshot=snap,
                                        require_caret=require_caret)
            self.post(lambda: self._start(text, how, x, y, title, force))

        threading.Thread(target=work, daemon=True).start()

    def _warn_uipi(self, x, y, level, force=False):
        """对面程序权限比本进程高，取不到字。必须说清楚，别静默失败。

        这个提示只在**用户确实做出了划词动作**时才弹（drag / dblclick /
        热键），不然后台随便点两下就冒窗，比不提示还烦。
        同一程序 8 秒内只提示一次 —— 用户往往会连续试好几下，
        一下一个窗口会把人淹没。

        level 拿不到是常态：普通权限下连对方的令牌都不让查（要读它
        本来就要更高权限），这时候别写"以未知权限运行"那种鬼话，
        直接说"以更高权限运行"更准确、也更好懂。
        """
        exe = W.foreground_exe() or ""
        now = time.time()
        if (not force and exe == self._uipi_last_exe
                and now - self._uipi_last_at < 8.0):
            return
        self._uipi_last_exe = exe
        self._uipi_last_at = now

        who = exe or "当前程序"
        # 只有确定知道是"管理员"才说管理员，其余一律"更高级别"
        if level == "管理员":
            desc = "管理员权限"
        elif level and level not in ("未知", ""):
            desc = "%s权限" % level
        else:
            desc = "比划词翻译更高的权限"

        self.toolbar.hide()
        self.popup.show(
            x, y, kind="error", text="", src_text="",
            msg="「%s」以%s运行，Windows 不允许跨权限读取里面的文字，"
                "所以划词在这里取不到内容。\n"
                "右键托盘图标 → 以管理员身份重启，之后就能翻了。" % (who, desc))

    def _mute(self, seconds):
        self._mute_until = time.time() + seconds
        try:
            self.watcher.suppress(seconds)
        except Exception:
            pass

    def _start(self, text, how, x, y, title="", force=False):
        # 权限墙：对面程序提权运行，UIA 和 Ctrl+C 都被 UIPI 挡着。
        # 先于 `if not text` 处理 —— 这种情况 text 一定是 None，
        # 上面那个早退会把它悄悄吞掉，用户就只剩"划了没反应"。
        if how and how.startswith("uipi"):
            lv = how.split(":", 1)[1] if ":" in how else ""
            self._warn_uipi(x, y, lv, force=force)
            return
        if not text:
            return
        text = " ".join(text.split())
        if len(text) < int(self.cfg["min_chars"]):
            return
        if len(text) > int(self.cfg["max_chars"]):
            self.toolbar.hide()
            self.popup.show(x, y, kind="error", text=text, src_text="",
                            msg="选中了 %d 个字，超过上限 %d。可在设置里调整。"
                                % (len(text), int(self.cfg["max_chars"])))
            return

        # 同一段文字、工具栏已经开着，就不重复弹（不然鼠标一动就闪）
        # 注意这条**不带时间窗**：工具栏是"待选动作"的状态，同一段字
        # 把它重新弹一次纯属抖动，跟"想重看译文"不是一回事。
        if (not force and text == self.last_text and self.toolbar.visible):
            return
        # 浮窗还开着、又是同一段文字：短时间内忽略（防抖），超过就当用户
        # 想重看一次，照常重新弹。
        #
        # 原来这里只有 `text == last_text and popup.visible`，没有时间窗，
        # 后果是致命的：浮窗一旦赖着不走（见 _handle_outside_down 那段），
        # 你之后再划同一段字 —— 翻译场景里"没看懂再划一次"是最常见的
        # 动作 —— 会被这行直接 return 掉，一点反应都没有。用户感知就是
        # 「划词没反应」，而实际上是"程序认为你已经看过了"。
        # 1.2s 是手抖的尺度；隔一两秒再划属于明确意图，必须让它重新翻。
        if (not force and text == self.last_text
                and self.popup.visible and not self.toolbar.visible
                and (time.time() - self.last_at) < 1.2):
            return

        self.last_text = text
        self.last_at = time.time()
        self.last_pos = (x, y)
        self._app_title = title
        # UIA 路径能拿到选区矩形，工具栏就贴着选区弹；剪贴板兜底拿不到，退化成贴鼠标
        self._sel_rect = getattr(W, "last_sel_rect", None)

        if self.cfg["toolbar_enabled"]:
            self._show_toolbar(text, x, y)
        else:
            # 关掉工具栏就是老行为：划完直接出译文
            self._translate(text, x, y)

    def _show_toolbar(self, text, x, y):
        self.popup.hide()
        self.toolbar.show(x, y, text, near_rect=self._sel_rect)
        # 工具栏弹出来时钩子会看到"点击落在工具栏上"，先静音它
        self._mute(0.35)

    # ------------------------------------------------------------ 工具栏动作

    def _on_action(self, action, text):
        """工具栏被点了一下。先收工具条，再按动作分派。"""
        x, y = self.last_pos
        self.toolbar.hide()
        self._mute(0.4)

        if action == "translate":
            self._translate(text, x, y)
        elif action == "copy":
            self._copy(text)
            self._toast("已复制")
        elif action == "search":
            ok, err = S.open_search(text, self.cfg["search_engine"])
            if not ok:
                self._toast("搜索失败：%s" % err, err=True)
        elif action == "speak":
            lang = self._guess_lang(text)
            ok, info = SP.say(text, lang)
            if not ok:
                self._toast(info, err=True)
        elif action == "explain":
            self._explain(text, x, y)
        elif action == "shot":
            self._shot()

    def _guess_lang(self, text):
        """朗读用哪种语音。有中文字符就当中文，否则跟随配置。"""
        for ch in text or "":
            if "\u4e00" <= ch <= "\u9fff":
                return "zh"
        cfg_src = (self.cfg["src_lang"] or "auto").split("-")[0]
        return "en" if cfg_src in ("auto", "en") else cfg_src

    def _toast(self, msg, err=False):
        """轻量提示。非错误类两秒后自己消失，错误类留着让人看清。"""
        x, y = W.get_cursor_pos()
        if err:
            self.popup.show(x, y, kind="error", text="", src_text="",
                            msg=msg)
            return
        self.popup.show(x, y, kind="explain", text="", content=msg, ms=0)
        self.root.after(1600, lambda: self.popup.hide())

    # ------------------------------------------------------------ 解释

    def _explain(self, text, x, y):
        self.popup.show(x, y, kind="explain_busy", text=text)
        url = self.cfg["llm_url"]
        key = self.cfg["llm_key"]
        # LM Studio 会无视错的模型名、偷偷拿当前加载的那个来回答。
        # 发请求前先对一眼名单，对不上就换成能用的，并在标题里说清楚。
        cfg_model = self.cfg["llm_model"]
        model, note = llm.resolve(url, cfg_model, key)
        if note:
            print("[lintrans] " + note)

        def done(content, dt):
            def apply():
                # 同上：用户可能等不及先把浮窗关了，这时候别硬把它美回来
                if not self.popup.visible:
                    return
                label = self._llm_source_label(dt)
                if note:
                    label = note + " · " + label
                self.popup.show(x, y, kind="explain", text=text,
                                content=content,
                                ms=dt * 1000,
                                source=label)
            self.post(apply)

        def fail(msg):
            def apply():
                if not self.popup.visible:
                    return
                self.popup.show(x, y, kind="error", text=text, src_text=text,
                                msg="解释失败：%s" % msg)
            self.post(apply)

        llm.explain_async(text, url, model, key, done, fail)

    def _llm_source_label(self, dt):
        host = (self.cfg["llm_url"] or "").lower()
        local = "127.0.0.1" in host or "localhost" in host
        return "%s · %.1fs" % ("本地模型" if local else "在线模型", dt)

    # ------------------------------------------------------------ 截图

    def _shot(self):
        """框选截图 → 剪贴板。

        遮罩是全屏 topmost 窗口，会盖住底下的一切，所以进遮罩之前
        必须先把工具栏/浮窗收掉，否则截图里会带上自己的窗口。
        grab_set 把输入独占过来，避免拖拽期间误触底下程序。

        截图本身不依赖任何外部服务，失败点只有"抓不到屏"
        （远程桌面、受保护内容、屏保刚退出），这时给个 toast 就完事。
        """
        from .shot import ShotOverlay

        self.popup.hide()
        self.toolbar.hide()
        # 遮罩一出现鼠标钩子就会看到"点了别的窗口"，先静音掉
        self._mute(1.2)

        ov = ShotOverlay(self.root, self.colors, self.cfg,
                         on_done=self._shot_done)
        # 给遮罩一点时间让工具栏/浮窗真的退出绘制再抓屏，
        # 否则可能抓到它们半隐半现的残影。60ms 在 165ms 动画结束之后了。
        self.root.after(80, self._shot_open, ov)

    def _shot_open(self, ov):
        ok = False
        try:
            ok = ov.show()
        except Exception as e:
            print("[shot] 打开遮罩失败: %s: %s" % (type(e).__name__, e))
        if not ok:
            try:
                ov.close()
            except Exception:
                pass
            self._toast("截图失败：抓不到屏幕", err=True)

    def _shot_done(self, img, rect):
        """遮罩回调（主线程）。img 为 None 表示用户取消。"""
        if img is None:
            return
        # 关键：写完剪贴板之后，把钩子再静音一会儿。
        # 用户框选截图时鼠标一定拖动超过 6px，钩子会判成"拖选"；
        # 遮罩已经关了、_mute(1.2) 也早过期，松手那一下很容易被误判。
        # 与其赌时序，不如在落笔的第一时间就把钩子压住。
        self._mute(1.0)
        ok, err = W.clipboard_set_image(img)
        if ok:
            self._toast("已截图 %d×%d，已复制" % img.size)
        else:
            self._toast("截图已裁好，但进剪贴板失败：%s" % err, err=True)

    @staticmethod
    def _has_cjk(text):
        return any("\u4e00" <= ch <= "\u9fff" for ch in (text or ""))

    def _translate(self, text, x, y):
        self._gen += 1
        gen = self._gen
        self.popup.show(x, y, kind="loading", text=text, src_text=text)

        src = self.cfg["src_lang"]
        dst = self.cfg["dst_lang"]
        eng = self.cfg["engine"]

        def done(res):
            def apply():
                if gen != self._gen:
                    return
                # gen 只是"有没有新的一次翻译把它顶掉"，挡不住"用户已经把
                # 浮窗关了"。判后者必须看 visible：用户在等译文的时候随手
                # 点一下空白，浮窗收起来了，这时候译文再弹回来，体感是自己
                # 按了关闭窗口反而冒出来——比关不掉更让人恼火。
                if not self.popup.visible:
                    return
                self.popup.show(x, y, kind="result", text=text, src_text=text, res=res)
                self._record(text, res)
                if self.cfg["auto_speak"]:
                    self._speak(text, res.src or src)
            self.post(apply)

        def fail(msg):
            def apply():
                if gen != self._gen:
                    return
                if not self.popup.visible:
                    return
                self.popup.show(x, y, kind="error", text=text, src_text=text,
                                msg=msg)
            self.post(apply)

        E.translate_async(text, src, dst, eng, done, fail)

    def _on_popup_closed(self):
        """用户按 ✕ 关掉浮窗（主线程）。

        把 _gen 往前推一格，让还在路上的译文/解释作废。不推的话，
        那个 gen 仍被认作"当前有效"，回调一到照样 show —— 关掉的窗口
        自己又弹回来。这不是防御性代码，是实测会发生的路径。
        """
        self._gen += 1

    def _record(self, text, res):
        # 语言对必须记「这次实际用的」，不能用配置里的目标语言。
        # 撞车换向之后实际目标是引擎换过的那个，记成配置值会让历史列表
        # 出现「英语→中文（简体）」配着英文译文这种自相矛盾的记录。
        store.add_history(
            text, res,
            getattr(res, "src", "") or self.cfg["src_lang"],
            getattr(res, "dst", "") or self.cfg["dst_lang"],
            getattr(self, "_app_title", ""))

    # ------------------------------------------------------------ 浮窗动作

    def _copy(self, text):
        W.clipboard_set_text(text)
        self._mute(0.3)

    def _speak(self, text, lang):
        _say(text, lang)

    def _save(self, src_text, res):
        # 同 _record：存实际语言对，别存配置值，免得收藏里也出现语言和译文对不上的条目
        store.add_favorite(src_text, res,
                           getattr(res, "src", "") or self.cfg["src_lang"],
                           getattr(res, "dst", "") or self.cfg["dst_lang"])

    def _retry(self):
        if self.last_text:
            self._translate(self.last_text, self.last_pos)

    def _retranslate(self, src, dst, text):
        if not text:
            return
        self.cfg.update(src_lang=src, dst_lang=dst)
        self.popup.src_code, self.popup.dst_code = src, dst
        self._translate(text, *self.last_pos)

    def _show_history(self):
        if self.history_win and self.history_win.top.winfo_exists():
            self.history_win.top.lift()
            return
        from .ui_settings import HistoryWindow
        self.history_win = HistoryWindow(
            self.root, self.colors,
            on_pick=lambda t: self._start(t, "history", *self.last_pos))

    def _show_settings(self):
        if self.settings_win and self.settings_win.top.winfo_exists():
            self.settings_win.top.lift()
            return
        from .ui_settings import SettingsWindow
        self.settings_win = SettingsWindow(
            self.root, self.colors, self.cfg,
            on_changed=self._on_setting_changed)

    def _on_setting_changed(self, key, value):
        if key in ("hotkey", "all"):
            self._apply_hotkey()
        if key in ("skip_exes", "all"):
            # 名单改了立刻换掉，不用重启。钩子在另一个线程里，
            # 但这里只是给一个集合换引用，读的那一侧每次都读
            # self.skip_exes，换引用是原子的，不需要加锁。
            try:
                self.watcher.skip_exes = W.normalize_exe_list(
                    self.cfg["skip_exes"])
                print("[cfg] 不取词的程序:%s" % (
                    "、".join(sorted(self.watcher.skip_exes)) or "(空)"))
            except Exception as e:
                print("[cfg] 更新名单失败: %s" % e)
        if key in ("src_lang", "dst_lang"):
            self.popup.set_langs(self.cfg["src_lang"], self.cfg["dst_lang"])
        if key in ("autostart", "all"):
            # 设置界面里的开关同样要落到注册表。
            # 注意 cfg 这时已经改好了（ui_settings._set 先写 cfg 再回调），
            # 所以直接 sync 到目标状态即可，不会反向覆盖。
            self._sync_autostart()
            self._sync_tray_menu()
        if key in ("theme", "all"):
            self.colors = T.resolve(self.cfg["theme"], T.system_is_dark())
            self.popup.restyle(self.colors)
            self.toolbar.restyle(self.colors)
            if key == "theme":
                self._apply_theme_live()

    def _apply_theme_live(self):
        # 主题改动对已开窗口生效：关掉重开，比逐个控件刷色更可靠
        if self.settings_win:
            self.settings_win.close()
            self.settings_win = None
            self.root.after(60, self._show_settings)

    def _apply_hotkey(self):
        spec = (self.cfg["hotkey"] or "alt+t").lower()
        ok = self.hotkey.start(spec)
        print("[init] 快捷键 %s: %s" % (spec, self._hotkey_note(ok, self.hotkey)))
        self._hotkey_ok = ok

        # 截图热键。注册失败不算致命（可能被别的截图软件占了），
        # 记下来，设置界面能读到；工具栏里的「截图」按钮照旧可用。
        sspec = (self.cfg["shot_hotkey"] or "alt+s").lower()
        sok = self.shot_hotkey.start(sspec)
        print("[init] 截图快捷键 %s: %s" % (sspec, self._hotkey_note(sok, self.shot_hotkey)))
        self._shot_hotkey_ok = sok

    @staticmethod
    def _hotkey_note(ok, listener):
        if ok:
            return "注册成功"
        err = listener.last_error() if hasattr(listener, "last_error") else 0
        if err == 1409:
            return "!! 被其它程序占用（err=1409）"
        return "!! 注册失败（err=%s）" % err if err else "!! 注册失败"

    # ------------------------------------------------------------ 托盘

    def _make_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception as e:
            print("[tray] 不可用: %s" % e)
            return

        def icon_image():
            s = 64
            img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.rounded_rectangle([2, 2, s - 2, s - 2], radius=15,
                                fill=(37, 99, 235, 255))
            d.line([14, 20, 24, 20], fill=(255, 255, 255, 255), width=4)
            d.line([19, 16, 19, 30], fill=(255, 255, 255, 255), width=4)
            d.line([14, 38, 24, 38], fill=(255, 255, 255, 255), width=4)
            d.line([40, 20, 50, 20], fill=(255, 255, 255, 255), width=4)
            d.line([45, 30, 45, 44], fill=(255, 255, 255, 255), width=4)
            d.line([40, 44, 50, 44], fill=(255, 255, 255, 255), width=4)
            return img

        def on_show(icon, item):
            self.post(lambda: self._handle_hotkey())

        def on_settings(icon, item):
            self.post(self._show_settings)

        def on_history(icon, item):
            self.post(self._show_history)

        def on_trigger(icon, item):
            def set_mode(m):
                def apply():
                    self.cfg.update(trigger=m)
                    self._sync_tray_menu()
                    print("[tray] 触发方式 → %s" % m)
                self.post(apply)
            return [pystray.MenuItem(
                        "选中即翻", lambda i, it: set_mode("select"),
                        checked=lambda it: self.cfg["trigger"] == "select",
                        radio=True),
                    pystray.MenuItem(
                        "快捷键呼出", lambda i, it: set_mode("hotkey"),
                        checked=lambda it: self.cfg["trigger"] == "hotkey",
                        radio=True)]

        def on_engine(icon, item):
            def set_eng(m):
                def apply():
                    self.cfg.update(engine=m)
                    self._sync_tray_menu()
                    print("[tray] 引擎 → %s" % m)
                self.post(apply)

            # pystray 会检查可调用对象的参数个数：
            # action 必须正好 (icon, item)，checked 正好 (item)。
            # 原来写成 lambda i, it, v=v: 带了第三个默认参数，
            # _assert_action 直接抛 ValueError，整个「翻译引擎」子菜单生不出来。
            # 变量用工厂函数闭包绑，别往签名里塞默认参数。
            def make(v, name):
                def act(i, it):
                    set_eng(v)

                def chk(it):
                    return self.cfg["engine"] == v
                return pystray.MenuItem(name, act, checked=chk, radio=True)

            return [make(v, name) for v, name in
                    (("online", "在线"), ("offline", "离线"), ("auto", "自动"))]

        def on_shot(icon, item):
            # 托盘里给个明面入口：快捷键的说法写在菜单项上，
            # 不然没人知道有这功能——原来「截图」只长在划词工具栏里，
            # 纯图片选不出字，等于根本没有入口。
            self.post(self._shot)

        def on_quit(icon, item):
            self.post(self.quit)

        def on_autostart(icon, item):
            self.post(self._toggle_autostart)

        def on_elevate(icon, item):
            self.post(self._relaunch_elevated)

        menu = pystray.Menu(
            pystray.MenuItem("翻译选中文字", on_show, default=True),
            pystray.MenuItem("截图（%s）" % (self.cfg["shot_hotkey"] or "alt+s").upper(),
                             on_shot),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("触发方式", on_trigger),
            pystray.MenuItem("翻译引擎", on_engine),
            pystray.Menu.SEPARATOR,
            # 开机自启放这儿：这是"这程序要不要活着"的问题，
            # 跟触发方式/引擎同属"怎么运行"，不塞进设置里让人多找一层。
            pystray.MenuItem("开机自启", on_autostart,
                             checked=lambda it: bool(self.cfg["autostart"])),
            # 权限这一项只在没提权时才露出来：已经提权的话它就是一句废话。
            # 有它才能解决「WorkBuddy 这类管理员程序里划词没反应」。
            pystray.MenuItem("以管理员身份重启", on_elevate,
                             visible=lambda it: not W.is_elevated()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("翻译记录", on_history),
            pystray.MenuItem("设置", on_settings),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", on_quit),
        )

        self.tray = pystray.Icon("lintrans", icon_image(), APP_NAME, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def _sync_tray_menu(self):
        try:
            if self.tray:
                self.tray.update_menu()
        except Exception:
            pass

    # ------------------------------------------------------------ 生命周期

    def quit(self):
        try:
            self.watcher.stop()
            self.hotkey.stop()
            self.shot_hotkey.stop()
            if self.tray:
                self.tray.stop()
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def run(self):
        self.root.mainloop()


def main():
    # 先接管旧实例再建 Tk：两个实例各挂一个全局鼠标钩子、各抢剪贴板，
    # 会让"换了新包却没变好"——修复明明在，却被后台的旧进程拖着。
    # 这里必须在任何 UI/钩子初始化之前完成。
    lock = None
    try:
        from . import single
        proceed, note = single.takeover()
        if not proceed:
            # 已经有个更新版本在跑。不弹框、不打扰，直接退出。
            # 这种情况多半是用户手笨点到了旧版 exe，新版还在托盘里好好的。
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0,
                    "已经有一个更新版本的划词翻译在运行。\n\n"
                    "请用新的那个（托盘里的小图标还在）。\n"
                    "这个较旧的程序不再启动，避免两个进程互相抢剪贴板。",
                    APP_NAME, 0x40)
            except Exception:
                pass
            return
        # 记下顶掉了几个，App 起来后提示一句
        try:
            App._replaced = int(note.split("=")[-1])
        except (ValueError, IndexError, AttributeError):
            App._replaced = 0
        lock = single.InstanceLock()
        if not lock.acquire():
            return
    except Exception:
        lock = None

    app = App()
    app.run()


if __name__ == "__main__":
    main()
