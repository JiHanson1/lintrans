# -*- coding: utf-8 -*-
"""PyInstaller 打包入口。

单独一个文件是为了让打包时 sys.path 干净：
直接拿 lintrans/__main__.py 当入口，PyInstaller 会把 lintrans
当顶层脚本而不是包，import 就断了。

支持一个隐藏的 `--selftest` 参数：exe 是 --windowed 编译的，没有控制台，
打包后要验证「离线引擎在 exe 里到底能不能用」就只能把结论写进文件。
    dist/划词翻译.exe --selftest
会在同目录生成 selftest.txt，里面有环境、语言包、译文、耗时。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _selftest():
    """把运行环境与离线翻译能力写成一份报告，供打包后验收。"""
    import io
    import time
    import traceback

    out = io.StringIO()
    def w(s=""):
        out.write(str(s) + "\n")

    w("=== 划词翻译 自检 ===")
    w("frozen      : %s" % getattr(sys, "frozen", False))
    w("executable  : %s" % sys.executable)
    w("_MEIPASS    : %s" % getattr(sys, "_MEIPASS", "(无)"))
    w("python      : %s" % sys.version.replace("\n", " "))
    w()

    try:
        from lintrans import engine as E
        w("offline_available : %s" % E.offline_available())
        w("installed_pairs   : %s" % (E.installed_pairs() or "（无）"))

        # offline_available() 内部 try/except 把真实异常吞了，只留一个 False。
        # 打包后它可能是「少收了某个 DLL」「MINISBD 模型没带上」等一堆原因，
        # 光看 False 完全无从下手。这里手动重走一遍 import，把栈打出来。
        if not E.offline_available():
            w()
            w("--- 离线引擎为 False，尝试复现真实异常 ---")
            try:
                E._prep_argos_env()
                import argostranslate.translate  # noqa: F401
                w("  import argostranslate.translate : 居然成功了？")
            except Exception:
                w("  import argostranslate.translate 失败：")
                w(traceback.format_exc())

        # 源码环境往往没装 argostranslate（只有打包才带上）。
        # 这句原来是裸 import，缺包直接打断整个自检，后面
        # 八九段（毛玻璃、单实例、截图链路…）全跑不到。
        # 缺包就跳过这一小段，别把整份自检拖死。
        try:
            import argostranslate.settings as S
            w("argos package_dir : %s" % S.package_data_dir)
            w("argos data_dir    : %s" % S.data_dir)
            w("chunk_type        : %s" % getattr(S, "chunk_type", "?"))
        except Exception as e:
            w("argos settings    : 跳过（%s）" % type(e).__name__)
        w()

        w("--- 重依赖检查（都应为 False 或 stub）---")
        for m in ("torch", "sympy", "spacy", "stanza", "onnxruntime",
                  "ctranslate2", "minisbd"):
            mod = sys.modules.get(m)
            if mod is None:
                w("  %-14s : 未导入" % m)
            else:
                f = getattr(mod, "__file__", "") or ""
                kind = "STUB" if "stubbed" in f else "真实"
                w("  %-14s : %s  %s" % (m, kind, f))
        w()

        w("--- 离线翻译实测 ---")
        cases = [
            ("zh", "en", "这个工具可以在任何软件里划选文字"),
            ("en", "zh", "Serendipity is the art of finding good things by chance"),
        ]
        for a, b, txt in cases:
            t0 = time.time()
            try:
                # engine 必须显式传 offline，否则默认走在线，验不出离线引擎
                r = E.translate(txt, a, b, "offline")
                w("  [%s→%s] %.2fs  engine=%s" % (a, b, time.time() - t0, r.engine))
                w("      %s" % r.text)
            except Exception as e:
                w("  [%s→%s] 失败：%s" % (a, b, e))
        # 再跑一次看热态耗时（命中缓存会是 0.00s，换个新句子才测得准）
        t0 = time.time()
        try:
            r = E.translate("今天天气不错，我们去公园吧。", "zh", "en", "offline")
            w("  新句子耗时    : %.3fs  %s" % (time.time() - t0, r.text))
        except Exception as e:
            w("  新句子失败    : %s" % e)

        # ---- 毛玻璃链路 ----
        # 这是打包后最容易静默坏掉的一段：fx 用 ctypes 直调 GDI 抓屏，
        # PyInstaller 的静态分析看不见这些调用；PIL 的 ImageEnhance /
        # ImageFilter 又是按需 import。任何一环缺失，界面上表现为
        # 「窗口是透明的、什么都没有」，控制台却一句错都不报。
        w()
        w("--- 毛玻璃链路实测 ---")
        try:
            from lintrans import fx
            w("  import fx        : OK")

            shot = fx.capture(0, 0, 200, 80)
            w("  capture 200x80   : %s"
              % ("%dx%d" % shot.size if shot else "失败（返回 None）"))

            base = "#F4F7FB"
            from PIL import Image as _PILImage
            for label, bg in (("白底", (255, 255, 255)),
                              ("黑底", (0, 0, 0)),
                              ("草绿", (120, 200, 110))):
                src = _PILImage.new("RGB", (200, 80), bg)
                # 变量名别叫 out —— 上面那个 out 是 StringIO 日志流，
                # 一旦被 Image 覆盖，后面每一句 w() 都会炸 write
                frz = fx.frost(src, base, strength=0.55, blur=10,
                               band=(26, 14))
                w("  frost %-4s      : RGB%s" % (label, frz.getpixel((100, 40))))

            card, main = fx.glass_card(0, 0, 200, 80, base, strength=0.55,
                                       radius=10, border="#FFFFFF")
            w("  glass_card       : %s  main=%s"
              % ("%dx%d" % card.size if card else "失败", main))
            if card:
                a = card.getpixel((0, 0))[3]
                b = card.getpixel((100, 40))[3]
                w("  alpha 圆角/中心  : %d / %d （圆角应≈0，中心应=255）"
                  % (a, b))
            w("  结论             : %s"
              % ("可用" if shot and card else "!! 不可用"))
        except Exception:
            w("!! 毛玻璃自检异常")
            w(traceback.format_exc())

        # ---- 截图链路 ----
        # 这条同样容易在打包后静默坏：app._shot() 里是函数体内
        # `from .shot import ShotOverlay`，PyInstaller 的静态分析跟不住，
        # 漏收的表现是「点截图没反应」，日志一片安静。
        # 另外剪贴板那条走的是 ctypes + CF_DIB 手拼字节流，
        # PIL 的 ImageGrab / ImageTk 缺一个都会挂，所以要真写一次剪贴板再读回来。
        w()
        w("--- 截图链路实测 ---")
        try:
            from lintrans import win32 as _W
            from lintrans.shot import ShotOverlay  # noqa: F401
            w("  import shot      : OK")

            vx, vy, vw, vh = _W.virtual_screen()
            w("  虚拟屏           : %dx%d @ (%d,%d)" % (vw, vh, vx, vy))

            # 造一张非 4 字节对齐宽度的四象限图（33 宽 = 99 字节/行），
            # 顺便验通道顺序、上下方向、行对齐这三项——它们错了不一定崩，
            # 但粘出去就是红蓝互换或一道道斜纹，比崩了还难查。
            from PIL import Image as _PILImage
            t = _PILImage.new("RGB", (33, 20), (255, 255, 255))
            for xx in range(16):
                for yy in range(10):
                    t.putpixel((xx, yy), (255, 0, 0))          # 左上红
                    t.putpixel((xx + 17, yy), (0, 255, 0))     # 右上绿
                    t.putpixel((xx, yy + 10), (0, 0, 255))     # 左下蓝
            okc, errc = _W.clipboard_set_image(t)
            w("  写剪贴板         : %s%s"
              % (okc, ("  " + errc) if errc else ""))
            if okc:
                from PIL import ImageGrab as _G
                back = _G.grabclipboard()
                if back is None:
                    w("  读回             : !! 读不到")
                else:
                    back = back.convert("RGB")
                    pts = {"左上": (8, 5, (255, 0, 0)),
                           "右上": (25, 5, (0, 255, 0)),
                           "左下": (8, 15, (0, 0, 255))}
                    bad = []
                    for nm, (px_, py_, want) in pts.items():
                        got = back.getpixel((px_, py_))
                        if max(abs(got[i] - want[i]) for i in range(3)) > 16:
                            bad.append("%s %s≠%s" % (nm, got, want))
                    w("  读回尺寸         : %s" % (back.size,))
                    w("  通道/方向抽检    : %s"
                      % ("全对" if not bad else "!! " + "；".join(bad)))
            w("  结论             : %s" % ("可用" if okc else "!! 不可用"))
        except Exception:
            w("!! 截图自检异常")
            w(traceback.format_exc())

        # ---- 单实例接管 ----
        # 这条是"换了新包却没变好"的元凶链路：新旧两个 exe 同时跑，
        # 各挂一个全局鼠标钩子、各抢剪贴板，修复明明在也被旧进程拖着。
        # 打包最容易漏的是 main() 里那句函数体内 `from . import single`，
        # 漏了不会报错，只会静默地允许多开。
        w()
        w("--- 单实例接管 ---")
        try:
            import time
            from lintrans import single as _S
            w("  import single    : OK")

            mpath, mname = _S._self_exe()
            w("  自身 exe         : %s" % (mname or "(源码态)"))
            w("  mtime            : %s"
              % (time.strftime("%Y-%m-%d %H:%M:%S",
                               time.localtime(_S._mtime(mpath)))
                 if mpath else "(源码态跳过)"))

            procs = _S._enum_procs()
            w("  可见进程数       : %d" % len(procs))

            lk = _S.InstanceLock("Local\\LinTrans.SelfTest.Mutex")
            a = lk.acquire()
            lk2 = _S.InstanceLock("Local\\LinTrans.SelfTest.Mutex")
            b = lk2.acquire(wait=0.2)
            lk.release()
            lk3 = _S.InstanceLock("Local\\LinTrans.SelfTest.Mutex")
            c = lk3.acquire(wait=0.2)
            lk3.release()
            w("  互斥体 独占/互斥/释放后 : %s / %s / %s" % (a, b, c))
            ok_lock = bool(a) and not b and bool(c)
            w("  结论             : %s" % ("可用" if ok_lock else "!! 不可用"))
        except Exception:
            w("!! 单实例自检异常")
            w(traceback.format_exc())

        # ---- 点别处收工具栏 + 截图热键 ----
        # 这两条都是"看着是卡住了、其实压根没实现"的坑：
        # ① 工具栏原来只能靠点自己的按钮收掉，点别处毫无反应，
        #    表现为一条横条长期挂在屏幕最上层；
        # ② 截图只长在划词工具栏里，纯图片选不出字 = 没有入口。
        # 打包最容易漏的是 hotkey 那条 RegisterHotKey，注册失败不报错。
        w()
        w("--- 取消选区收工具栏 + 截图热键 ---")
        try:
            from lintrans import win32 as _W
            hk = _W.HotkeyListener.parse
            w("  alt+s 解析       : %s" % (hk("alt+s"),))
            w("  alt+t 解析       : %s" % (hk("alt+t"),))
            ok_s = hk("alt+s") == (1, 83)     # MOD_ALT, 'S'
            w("  alt+s 是否可用   : %s" % ("是" if ok_s else "!! 否"))

            # 钩子必须收 on_outside_down，否则"点别处"永远收不到通知
            import inspect as _ins
            sig = _ins.signature(_W.MouseWatcher.__init__)
            has_cb = "on_outside_down" in sig.parameters
            w("  钩子支持点别处回调 : %s" % ("是" if has_cb else "!! 否"))

            # 默认配置里必须有 shot_hotkey，否则读出来是空串 → 热键注册失败
            from lintrans.config import DEFAULTS as _D
            sh = _D.get("shot_hotkey")
            w("  默认截图热键     : %s" % (sh or "!! 缺失"))

            # 真注册一次。光是 parse 能解析、start() 返回 True 都不算数 ——
            # HotkeyListener.start() 只负责把线程拉起来就 return True，
            # 真正的 RegisterHotKey 在线程里，失败了只把 _tid 置 None 就
            # 静默退出，调用方完全看不出来。所以这里必须自己真注册一遍：
            # 成功 → 这个组合当前可用；失败 → 要么写法有问题、要么被别的
            # 程序占了（此时主程序里那条热键就是死的，界面上却显示"已启用"）。
            # 注意：用 use_last_error=True 才能读到真错误码，windll 默认读不到。
            import ctypes as _ct
            _u32 = _ct.WinDLL("user32", use_last_error=True)
            reg_ok = {}
            for name, spec in (("alt+t", hk("alt+t")),
                               ("alt+s", hk("alt+s"))):
                if not spec:
                    reg_ok[name] = None
                    continue
                mods, vk = spec
                hid = 0x7F01 if name == "alt+t" else 0x7F02
                r = _u32.RegisterHotKey(None, hid, mods, vk)
                err = _ct.get_last_error()
                if r:
                    _u32.UnregisterHotKey(None, hid)
                reg_ok[name] = bool(r)
                w("  %s 真注册     : %s%s"
                  % (name, "成功" if r else "!! 失败",
                     "" if r else " (err=%d %s)"
                     % (err, "已被占用" if err == 1409 else "其它")))

            real_ok = reg_ok.get("alt+s") is True
            w("  结论             : %s"
              % ("可用" if (ok_s and has_cb and sh and real_ok) else "!! 不完整"))
        except Exception:
            w("!! 该段自检异常")
            w(traceback.format_exc())
    except Exception:
        w("!! 自检异常")
        w(traceback.format_exc())

    # exe 里 __file__ 在临时解包目录，报告要写到 exe 旁边
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) \
        else os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(base, "selftest.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(out.getvalue())
    except Exception:
        # 写到用户目录兜底
        path = os.path.join(os.path.expanduser("~"), "selftest.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(out.getvalue())
    return path


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        p = _selftest()
        # 用 messagebox 显式告诉用户跑完了，不然双击没反应像卡死。
        # 但这句是模态阻塞的：自动化验收时 `exe --selftest > out.txt` 会把
        # 进程挂在这个框上，报告明明已经写全了，却被 timeout 记成 124。
        # 所以只在「stdout 是控制台」时弹框；被重定向/管道接走就当作
        # 无人值守，直接退出，让退出码能真实反映成败。
        interactive = True
        try:
            interactive = bool(sys.stdout) and sys.stdout.isatty()
        except Exception:
            interactive = False
        if interactive:
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0, "自检完成，报告已写到：\n%s" % p, "划词翻译", 0x40)
            except Exception:
                pass
        else:
            try:
                print("自检完成：%s" % p)
            except Exception:
                pass
        sys.exit(0)

    from lintrans.app import main  # noqa: E402
    main()
