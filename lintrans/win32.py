# -*- coding: utf-8 -*-
"""Windows 原生能力封装：全局鼠标钩子、剪贴板、模拟按键、取选中文字、全局热键。

全部用 ctypes 直连 Win32，不依赖第三方库。
"""
import ctypes
import ctypes.wintypes as wt
import os
import threading
import time

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32
# 要读错误码必须显式开 use_last_error。windll.* 是 False，
# get_last_error() 永远返回 0，排查热键被占用时会得到假信息。
_u32_err = ctypes.WinDLL("user32", use_last_error=True)

# ------------------------------------------------------------------ 类型声明

u32.SetWindowsHookExW.restype = wt.HHOOK
u32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wt.HINSTANCE, wt.DWORD]
u32.CallNextHookEx.restype = ctypes.c_void_p
u32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
u32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
u32.WindowFromPoint.argtypes = [wt.POINT]
u32.WindowFromPoint.restype = wt.HWND
u32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
u32.GetAncestor.restype = wt.HWND

GA_ROOT = 2

k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
k32.GlobalAlloc.restype = wt.HANDLE
k32.GlobalLock.argtypes = [wt.HANDLE]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalUnlock.argtypes = [wt.HANDLE]
k32.GlobalSize.argtypes = [wt.HANDLE]
k32.GlobalSize.restype = ctypes.c_size_t

u32.OpenClipboard.argtypes = [wt.HWND]
u32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
u32.SetClipboardData.restype = wt.HANDLE
u32.GetClipboardData.argtypes = [wt.UINT]
u32.GetClipboardData.restype = wt.HANDLE

WH_MOUSE_LL = 14
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONUP = 0x0205
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def enable_dpi_awareness():
    """必须早于 Tk 创建，否则坐标在缩放屏上会偏。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            u32.SetProcessDPIAware()
        except Exception:
            pass


def get_cursor_pos():
    pt = wt.POINT()
    u32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


# ------------------------------------------------------------------ 前台程序

# 查询进程映像名要用到的绑定。用 use_last_error 的那个 dll，
# 失败时能拿到真实错误码（windll 版本的 get_last_error 永远是 0）。
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.GetWindowThreadProcessId.restype = wt.DWORD
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.OpenProcess.restype = wt.HANDLE
k32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
k32.QueryFullProcessImageNameW.restype = wt.BOOL
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.CloseHandle.restype = wt.BOOL

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 进程名缓存：钩子每次松手都要问一遍，跨进程 OpenProcess 不能太频繁。
# key 是 (hwnd, pid)，窗口复用时 pid 一般不变，缓存十分钟足够。
_proc_cache = {}
_proc_cache_lock = threading.Lock()
_PROC_TTL = 600.0


def exe_name_of(hwnd):
    """窗口所属进程的 exe 文件名，小写；失败返回空串。

    为什么不能只看窗口标题：CAD 的标题是「图纸名.dwg - AutoCAD」，
    用户另存成什么名字都可能，靠标题匹配必然漏。进程名是稳定的。
    """
    if not hwnd:
        return ""
    pid = wt.DWORD(0)
    try:
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    except Exception:
        return ""
    if not pid.value:
        return ""

    key = (int(hwnd), int(pid.value))
    now = time.time()
    with _proc_cache_lock:
        hit = _proc_cache.get(key)
        if hit and now - hit[1] < _PROC_TTL:
            return hit[0]

    name = ""
    h = None
    try:
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if h:
            buf = ctypes.create_unicode_buffer(1024)
            n = wt.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                name = os.path.basename(buf.value).lower()
    except Exception:
        name = ""
    finally:
        if h:
            try:
                k32.CloseHandle(h)
            except Exception:
                pass

    with _proc_cache_lock:
        _proc_cache[key] = (name, now)
        # 缓存别无限长，顺手清掉过期的
        if len(_proc_cache) > 200:
            for k, (v, t) in list(_proc_cache.items()):
                if now - t >= _PROC_TTL:
                    _proc_cache.pop(k, None)
    return name


def foreground_exe():
    """当前前台程序的 exe 名（小写）。"""
    try:
        return exe_name_of(u32.GetForegroundWindow())
    except Exception:
        return ""


# ------------------------------------------------------------------ 权限对等
#
# 为什么需要这一节（2026-12-28 实测）
# ---------------------------------
# WorkBuddy 桌面版是**以管理员权限**安装和运行的（实测完整性级别 0x3000），
# 而划词翻译是普通权限（0x2000）。Windows 的 UIPI（用户界面特权隔离）
# 会把跨权限的可访问性树直接砍掉：
#
#   管理员进程去读 WorkBuddy → 475 个控件，UIA 完全可用
#   普通进程去读 WorkBuddy   → 只剩 1 个空的根节点，什么都读不到
#
# 更糟的是它不只是"读不到"，是**静默地**读不到 —— 不抛异常、不报错，
# 就是给你一个空壳。于是 selected_text 走 UIA 拿到 None，退到剪贴板，
# 而 send_input 的 Ctrl+C 同样被 UIPI 拦下（不对提权窗口投递按键），
# 剪贴板里永远等不到新内容。用户看到的就是「在 WorkBuddy 里划词没反应」，
# 而且没有任何提示。
#
# 所以：① 自己提权（走 autostart 的计划任务，开机不弹 UAC）；
#      ② 提不了权时，至少把原因说清楚，而不是假装在干活。

adv32 = ctypes.WinDLL("advapi32", use_last_error=True)
adv32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
adv32.OpenProcessToken.restype = wt.BOOL
adv32.GetTokenInformation.argtypes = [
    wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
    ctypes.POINTER(wt.DWORD)]
adv32.GetTokenInformation.restype = wt.BOOL
adv32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
adv32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
adv32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
adv32.GetSidSubAuthority.restype = ctypes.POINTER(ctypes.c_ulong)

TOKEN_QUERY = 0x0008
TokenElevation = 20
TokenIntegrityLevel = 25

# 完整性级别。数值越大权限越高，跨级读 UIA 就会被 UIPI 拦。
IL_UNTRUSTED, IL_LOW, IL_MEDIUM = 0x0000, 0x1000, 0x2000
IL_HIGH, IL_SYSTEM, IL_PROTECTED = 0x3000, 0x4000, 0x5000

_LEVEL_NAMES = {
    IL_UNTRUSTED: "不受信任", IL_LOW: "低", IL_MEDIUM: "普通",
    IL_HIGH: "管理员", IL_SYSTEM: "系统", IL_PROTECTED: "受保护",
}


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wt.DWORD)]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


def _token_level(pid):
    """进程的完整性级别 RID；拿不到返回 None。

    拿不到通常意味着"这个进程比我权限高，连令牌都不让查" ——
    这种情况下答案显然也是"高"，由调用方按"更高"处理。
    """
    h = None
    try:
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        ht = wt.HANDLE()
        if not adv32.OpenProcessToken(h, TOKEN_QUERY, ctypes.byref(ht)):
            return None
        try:
            size = wt.DWORD()
            adv32.GetTokenInformation(ht, TokenIntegrityLevel, None, 0,
                                      ctypes.byref(size))
            if not size.value:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if not adv32.GetTokenInformation(
                    ht, TokenIntegrityLevel, buf, size.value,
                    ctypes.byref(size)):
                return None
            tml = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
            cnt = adv32.GetSidSubAuthorityCount(tml.Label.Sid)
            if not cnt:
                return None
            sub = adv32.GetSidSubAuthority(tml.Label.Sid, cnt.contents.value - 1)
            return sub.contents.value if sub else None
        finally:
            k32.CloseHandle(ht)
    except Exception:
        return None
    finally:
        if h:
            try:
                k32.CloseHandle(h)
            except Exception:
                pass


_self_level = None

# 进程权限级别缓存，同 _proc_cache：按 pid 存，进程权限跑起来不会变。
_level_cache = {}


def self_level():
    """本进程的完整性级别（缓存，跑起来就不会变了）。"""
    global _self_level
    if _self_level is None:
        try:
            _self_level = _token_level(k32.GetCurrentProcessId())
        except Exception:
            _self_level = None
    return _self_level


def is_elevated():
    """本进程是不是以管理员身份在跑。"""
    lv = self_level()
    return bool(lv is not None and lv >= IL_HIGH)


def level_name(lv):
    if lv is None:
        return "未知"
    return _LEVEL_NAMES.get(lv, "0x%X" % lv)


def blocked_by_uipi(hwnd):
    """这个窗口是不是"权限比我高、我读不到"的那种。

    返回 (是否被拦, 对方级别)。注意"查不到级别"也算被拦：
    连令牌都不让查，可访问性树更不可能让我读。

    带缓存：这条要在每次取词时问一遍，跨进程 OpenProcess 不能太频繁。
    进程权限跑起来就不会变，按 pid 缓存 10 分钟足够。
    """
    if not hwnd:
        return False, None
    pid = wt.DWORD(0)
    try:
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    except Exception:
        return False, None
    if not pid.value:
        return False, None

    key = int(pid.value)
    now = time.time()
    with _proc_cache_lock:
        hit = _level_cache.get(key)
        if hit and now - hit[1] < _PROC_TTL:
            theirs = hit[0]
            mine = self_level()
            if theirs is None:
                return bool(mine is not None and mine < IL_SYSTEM), None
            if mine is None:
                return False, theirs
            return bool(theirs > mine), theirs

    theirs = _token_level(pid.value)
    with _proc_cache_lock:
        _level_cache[key] = (theirs, now)
        if len(_level_cache) > 200:
            for k, (_v, t) in list(_level_cache.items()):
                if now - t >= _PROC_TTL:
                    _level_cache.pop(k, None)

    mine = self_level()
    if theirs is None:
        # 查不到：多半是系统级 / 受保护进程。自己已经是最高权限时不算被拦。
        return bool(mine is not None and mine < IL_SYSTEM), None
    if mine is None:
        return False, theirs
    return bool(theirs > mine), theirs


def normalize_exe_list(items):
    """把用户填的名单标准化成可比对的小写 exe 名集合。

    用户不会照着 printf 的格式填：可能写 "CAD"、"acad"、"AutoCAD.exe"、
    也可能一行一个粘贴进来。这里统一：去空白、去路径、补 .exe、转小写。
    顺带支持 "acad" 这种只写主名的写法 —— 存成 "acad.exe" 去精确比对，
    不做模糊匹配（模糊匹配会误伤 acadexpress.exe 这类工具）。
    """
    out = set()
    for raw in (items or ()):
        s = str(raw or "").strip().strip('"').strip("'")
        if not s or s.startswith("#"):
            continue
        # 允许填完整路径：C:\...\acad.exe
        s = s.replace("/", "\\").rsplit("\\", 1)[-1]
        s = s.lower()
        if not s.endswith(".exe"):
            s += ".exe"
        out.add(s)
    return out


# ------------------------------------------------------------------ 文本光标

class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD),
                ("flags", wt.DWORD),
                ("hwndActive", wt.HWND),
                ("hwndFocus", wt.HWND),
                ("hwndCapture", wt.HWND),
                ("hwndMenuOwner", wt.HWND),
                ("hwndMoveSize", wt.HWND),
                ("hwndCaret", wt.HWND),
                ("rcCaret", wt.RECT)]


u32.GetGUIThreadInfo.argtypes = [wt.DWORD, ctypes.POINTER(GUITHREADINFO)]
u32.GetGUIThreadInfo.restype = wt.BOOL


def has_text_caret(hwnd=None):
    """窗口线程当前有没有"闪的那个竖线"光标。

    这是判断「这个界面到底能不能选文字」最便宜的信号：
      - 记事本 / 浏览器地址栏 / Office 正文 -> 有
      - CAD 图形区 / 看图软件 / 游戏画面   -> 没有
    取词兜底要往当前程序发 Ctrl+C，只有真的能选文字时才该发。
    """
    try:
        if hwnd is None:
            hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return False
        tid = u32.GetWindowThreadProcessId(hwnd, None)
        if not tid:
            return False
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if not u32.GetGUIThreadInfo(tid, ctypes.byref(gti)):
            return False
        return bool(gti.hwndCaret)
    except Exception:
        return False


# ------------------------------------------------------------------ 剪贴板

def clipboard_get_text():
    for _ in range(6):
        if u32.OpenClipboard(None):
            try:
                h = u32.GetClipboardData(CF_UNICODETEXT)
                if not h:
                    return None
                p = k32.GlobalLock(h)
                if not p:
                    return None
                try:
                    return ctypes.wstring_at(p)
                finally:
                    k32.GlobalUnlock(h)
            finally:
                u32.CloseClipboard()
        time.sleep(0.02)
    return None


def clipboard_set_text(text):
    for _ in range(6):
        if u32.OpenClipboard(None):
            try:
                u32.EmptyClipboard()
                if text is None:
                    return True
                buf = ctypes.create_unicode_buffer(text)
                size = ctypes.sizeof(buf)
                h = k32.GlobalAlloc(GMEM_MOVEABLE, size)
                if not h:
                    return False
                p = k32.GlobalLock(h)
                if not p:
                    return False
                try:
                    ctypes.memmove(p, buf, size)
                finally:
                    k32.GlobalUnlock(h)
                return bool(u32.SetClipboardData(CF_UNICODETEXT, h))
            finally:
                u32.CloseClipboard()
        time.sleep(0.02)
    return False


def clipboard_seq():
    """剪贴板版本号，用来判断 Ctrl+C 是否真的改写了内容。"""
    return u32.GetClipboardSequenceNumber()


CF_DIB = 8


def clipboard_set_image(img):
    """把 PIL Image 写进剪贴板（CF_DIB）。返回 (ok, 错误说明)。

    为什么是 DIB 而不是 CF_BITMAP
    ---------------------------
    CF_BITMAP 传的是 GDI 位图句柄，句柄归属调用进程。程序退出或者位图
    还挂在某个 DC 上时，别的程序去取就是空的。CF_DIB 是一段自包含的
    字节流（信息头 + 像素），谁拿到都能自己还原——剪贴板放图的标准做法。

    三个必须踩对的细节
    ----------------
    1. **通道顺序**：PIL 的 RGB tobytes() 是 R,G,B，而 24 位 DIB 要 B,G,R。
       不换通道贴出去，红蓝互换，人像变鬼片。
    2. **自下而上**：DIB 的扫描行从底部开始存。biHeight 写正数就必须
       先把图像上下翻转；写负数（top-down DIB）可以不翻，但 Windows
       画图等老程序对 top-down DIB 支持不一致，所以选翻转 + 正高度。
    3. **4 字节行对齐**：每行字节数必须是 4 的倍数。RGB 是 3 字节/像素，
       宽 361 的图一行 1083 字节，不对齐就会整体错位成大斜纹。
    """
    try:
        from PIL import Image as _I
    except Exception as e:
        return False, "缺少 Pillow：%s" % e
    if img is None:
        return False, "没有图"

    try:
        im = img if img.mode == "RGB" else img.convert("RGB")
        # 通道换序 R,G,B → B,G,R
        r, g, b = im.split()
        im = _I.merge("RGB", (b, g, r))
        im = im.transpose(_I.FLIP_TOP_BOTTOM)      # 自下而上

        w, h = im.size
        stride = ((w * 3 + 3) // 4) * 4
        pad = stride - w * 3
        raw = im.tobytes()

        if pad:
            buf = bytearray()
            row = w * 3
            for y in range(h):
                buf += raw[y * row:(y + 1) * row]
                buf += b"\x00" * pad
            body = bytes(buf)
        else:
            body = raw

        import struct
        hdr = struct.pack("<IiiHHIIiiII",
                          40, w, h, 1, 24, 0, len(body), 2835, 2835, 0, 0)
        return _put_dib(hdr + body)
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _put_dib(blob):
    """把 DIB 字节流塞进剪贴板。剪贴板常被输入法/剪贴板管理器抢占，重试几次。"""
    GMEM_MOVEABLE = 0x0002
    for _ in range(6):
        if u32.OpenClipboard(None):
            try:
                u32.EmptyClipboard()
                size = len(blob)
                hmem = k32.GlobalAlloc(GMEM_MOVEABLE, size)
                if not hmem:
                    return False, "GlobalAlloc 失败"
                p = k32.GlobalLock(hmem)
                if not p:
                    return False, "GlobalLock 失败"
                try:
                    ctypes.memmove(p, blob, size)
                finally:
                    k32.GlobalUnlock(hmem)
                if not u32.SetClipboardData(CF_DIB, hmem):
                    return False, "SetClipboardData 失败"
                # 成功后 hmem 归系统所有，绝对不要自己 GlobalFree，
                # 否则剪贴板里是个野指针，粘贴时直接崩。
                return True, ""
            finally:
                u32.CloseClipboard()
        time.sleep(0.02)
    return False, "剪贴板被别的程序占着"


def virtual_screen():
    """整个虚拟桌面（所有显示器拼起来）的 (x, y, w, h)。

    多显示器时副屏在左侧就是负坐标，GetSystemMetrics(0/1) 只给主屏尺寸，
    照那个抓会漏掉副屏。必须用 SM_XVIRTUALSCREEN(76) 这一组。
    """
    return (u32.GetSystemMetrics(76), u32.GetSystemMetrics(77),
            u32.GetSystemMetrics(78), u32.GetSystemMetrics(79))




# ------------------------------------------------------------------ 模拟按键

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


u32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
u32.SendInput.restype = wt.UINT

KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_C = 0x43


u32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
u32.MapVirtualKeyW.restype = wt.UINT


def _key(vk, up=False, ext=False):
    """构造一条键盘事件。必须带扫描码，否则很多应用不认。"""
    i = INPUT()
    i.type = 1
    i.u.ki.wVk = vk
    i.u.ki.wScan = u32.MapVirtualKeyW(vk, 0)
    flags = 0
    if up:
        flags |= KEYEVENTF_KEYUP
    if ext:
        flags |= 0x0001
    i.u.ki.dwFlags = flags
    return i


def send_input(items):
    """发一组输入事件。必须用 cast 传指针，直接传数组 ctypes 会静默失败。"""
    n = len(items)
    arr = (INPUT * n)(*items)
    return u32.SendInput(n, ctypes.cast(arr, ctypes.POINTER(INPUT)),
                         ctypes.sizeof(INPUT))


def send_ctrl_c():
    return send_input([_key(VK_CONTROL), _key(VK_C),
                       _key(VK_C, True), _key(VK_CONTROL, True)]) == 4


# ------------------------------------------------------------------ 读取选中文字

_uia = None
_uia_failed = False
_uia_lock = threading.Lock()

# 最近一次 UIA 读到的选区屏幕矩形 (l, t, r, b)。
# 工具栏靠它贴着选区弹；剪贴板兜底路径拿不到矩形，那里就是 None。
last_sel_rect = None


def _get_uia():
    """延迟加载 UI Automation。失败一次就不再重试。"""
    global _uia, _uia_failed
    if _uia is not None or _uia_failed:
        return _uia
    with _uia_lock:
        if _uia is not None or _uia_failed:
            return _uia
        try:
            import comtypes.client
            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA
            _uia = (UIA, comtypes.client.CreateObject(
                UIA.CUIAutomation, interface=UIA.IUIAutomation))
        except Exception:
            _uia_failed = True
            _uia = None
    return _uia


def _uia_text_from(node, UIA):
    """从元素上取 TextPattern 的选中文字，找不到返回 None。

    顺手把选区矩形记到 last_sel_rect——工具栏贴着选区下方弹才不挡眼睛。
    """
    global last_sel_rect
    try:
        pat = node.GetCurrentPattern(UIA.UIA_TextPatternId)
    except Exception:
        return None
    if not pat:
        return None
    try:
        tp = pat.QueryInterface(UIA.IUIAutomationTextPattern)
        ranges = tp.GetSelection()
        if not ranges or ranges.Length == 0:
            return None
        chunks = []
        rect = None
        for i in range(ranges.Length):
            r = ranges.GetElement(i)
            t = r.GetText(-1)
            if t:
                chunks.append(t)
            if rect is None:
                rect = _range_rect(r)
        out = "".join(chunks)
        if out and rect:
            last_sel_rect = rect
        return out or None
    except Exception:
        return None


def _range_rect(rng):
    """TextRange 的屏幕矩形 (l, t, r, b)。取不到返回 None。

    多行的 range 会返回多个矩形，这里只取整体外框：
    工具栏贴在"整个选区"下方，比贴在最后一行下方更符合直觉。
    """
    try:
        arr = rng.GetBoundingRectangles()
    except Exception:
        return None
    if not arr:
        return None
    # GetBoundingRectangles 返回的是 double 数组，4 个一组
    try:
        vals = [float(v) for v in arr]
    except Exception:
        return None
    if len(vals) < 4:
        return None
    xs, ys = [], []
    for i in range(0, len(vals) - 3, 4):
        l, t, w, h = vals[i], vals[i + 1], vals[i + 2], vals[i + 3]
        if w <= 0 or h <= 0:
            continue
        xs.append((l, l + w))
        ys.append((t, t + h))
    if not xs:
        return None
    return (int(min(a for a, _ in xs)), int(min(b for _, b in ys)),
            int(max(b for _, b in xs)), int(max(b for _, b in ys)))


def uia_selected_text_raw(x=None, y=None):
    """用 UI Automation 无损读取选中文字，不碰剪贴板。取不到返回 None。"""
    got = _get_uia()
    if not got:
        return None
    UIA, auto = got
    candidates = []

    try:
        if x is not None and y is not None:
            pt = wt.POINT(int(x), int(y))
            try:
                el = auto.ElementFromPoint(pt)
                if el:
                    candidates.append(el)
                    # 文本控件常常是叶子节点的父级
                    try:
                        walker = auto.ControlViewWalker
                        for _ in range(4):
                            el = walker.GetParentElement(el)
                            if not el:
                                break
                            candidates.append(el)
                    except Exception:
                        pass
            except Exception:
                pass
    except Exception:
        pass

    try:
        focused = auto.GetFocusedElement()
        if focused:
            candidates.insert(0, focused)
    except Exception:
        pass

    for node in candidates:
        txt = _uia_text_from(node, UIA)
        if txt and txt.strip():
            return txt.strip()
    return None


# UIA 是跨进程 COM 调用，遇到某些控件（比如 Tk 的 Text、部分自绘界面）
# 会一直不返回。实测 Tk Text 上 GetFocusedElement 那条链卡死超过 8 秒，
# 而且卡住期间连累后面的剪贴板兜底（同一线程出不去）。
# 所以给它一个硬超时：超时就永久降级到剪贴板，不再尝试 UIA。
_UIA_TIMEOUT = 1.5
_uia_blocked = False


def uia_selected_text(x=None, y=None):
    """带超时的 UIA 取词。超时一次就永久降级到剪贴板。

    UI Automation 是跨进程 COM 调用，某些控件（Tk Text、部分自绘界面）
    会永不返回。这里用一次性守护线程 + 超时兜底，绝不阻塞取词主流程。
    """
    global _uia_blocked
    if _uia_blocked:
        return None

    global last_sel_rect
    last_sel_rect = None        # 每轮重新算，别拿上一次的旧位置

    box = {}

    def run():
        try:
            box["v"] = uia_selected_text_raw(x, y)
            box["ok"] = True
        except Exception:
            box["ok"] = True        # 抛异常也算"跑完了"，不必再等
            box["v"] = None

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(_UIA_TIMEOUT)

    if th.is_alive():
        # 还卡在里面。放弃 UIA，本次和以后都走剪贴板。
        _uia_blocked = True
        return None
    return box.get("v")


CF_BITMAP = 2
CF_METAFILEPICT = 3
CF_PALETTE = 9
CF_ENHMETAFILE = 14
CF_HDROP = 15
CF_LOCALE = 16
CF_DIBV5 = 17
CF_OWNERDISPLAY = 0x0080
CF_DSPBITMAP = 0x0082
CF_DSPMETAFILEPICT = 0x0083
CF_DSPENHMETAFILE = 0x008E
CF_PRIVATEFIRST = 0x0200
CF_PRIVATELAST = 0x02FF
CF_GDIOBJFIRST = 0x0300
CF_GDIOBJLAST = 0x03FF

# 句柄型格式：想还原就得克隆一份 GDI 资源（CopyImage / CopyEnhMetaFile），
# 直接 SetClipboardData 原来那个句柄会被系统在 EmptyClipboard 时连带销毁，
# 之后粘贴出来就是个野指针。这里用 Win32 自己克隆，不做二次实现。
# 解不了的老式私有格式（OWNERDISPLAY / DSPBITMAP 这类）只能放弃，
# 但它们在现实里几乎绝迹。
_CLONE_CF = {CF_BITMAP, CF_PALETTE, CF_ENHMETAFILE}

# 这几个 API 返回的都是 64 位句柄。不显式声明 restype，ctypes 默认按
# c_int 截断，高 32 位一丢就是个野句柄——粘贴时直接崩或者贴出花屏。
#
# 坑：CopyImage 在 user32.dll，CopyPalette / CopyEnhMetaFile 在 gdi32.dll，
# 位置不统一，写错了就是 AttributeError: function not found。所以这里
# 按名字去两个 DLL 里找，找到哪个算哪个，找不到就降级（不克隆该格式）。
def _resolve(names, argtypes=None, restype=wt.HANDLE):
    for dll in (gdi32, u32):
        for nm in names:
            try:
                fn = getattr(dll, nm)
            except Exception:
                continue
            if argtypes:
                fn.argtypes = argtypes
            fn.restype = restype
            return fn
    return None


_copy_image = _resolve(["CopyImage"],
                       [wt.HANDLE, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT])
_copy_palette = _resolve(["CopyPalette"], [wt.HANDLE, wt.HANDLE])
_copy_emf = _resolve(["CopyEnhMetaFileW", "CopyEnhMetaFileA"], [wt.HANDLE, wt.LPCWSTR])
_delete_object = _resolve(["DeleteObject"], [wt.HANDLE], wt.BOOL)
_delete_emf = _resolve(["DeleteEnhMetaFile"], [wt.HANDLE], wt.BOOL)

u32.EnumClipboardFormats.argtypes = [wt.UINT]
u32.EnumClipboardFormats.restype = wt.UINT
u32.GetClipboardData.argtypes = [wt.UINT]
u32.GetClipboardData.restype = wt.HANDLE


def _clone_gdi(fmt, h):
    """给剪贴板里某个句柄型格式做个独立副本，失败返回 None。"""
    if not h:
        return None
    try:
        if fmt == CF_BITMAP and _copy_image:
            IMAGE_BITMAP, LR_COPYRETURNORG, LR_COPYDELETEORG = 0, 0x0004, 0x0008
            return _copy_image(h, IMAGE_BITMAP, 0, 0,
                               LR_COPYRETURNORG | LR_COPYDELETEORG)
        if fmt == CF_PALETTE and _copy_palette:
            return _copy_palette(h, h)
        if fmt == CF_ENHMETAFILE and _copy_emf:
            return _copy_emf(h, None)
    except Exception:
        pass
    return None


def _free_clone(fmt, h):
    """释放自己克隆出来的副本。剪贴板已经收下的话句柄归系统，不能删。"""
    if not h:
        return
    try:
        if fmt == CF_ENHMETAFILE:
            if _delete_emf:
                _delete_emf(h)
        elif _delete_object:
            _delete_object(h)
    except Exception:
        pass


def clipboard_snapshot():
    """把剪贴板里所有能救的格式都复制一份出来，返回 [(格式, kind, 数据)]。

    为什么要快照全部而不是只存文本
    ------------------------------
    原来为了还原，只抓了 CF_UNICODETEXT。剪贴板里如果是一张图
    （刚截完图、刚复制了张图），get_text 拿到 None，代码就以为
    「原本什么都没有」，还原时 EmptyClipboard() 什么都不放回——
    用户刚截的图当场蒸发。这是实测复现过的事故。

    现在把每一个格式都拍下来：内存块（DIB / 文本 / HTML…）直接拷字节，
    GDI 句柄（BITMAP / PALETTE / ENHMETAFILE）克隆副本。还原时逐个塞回去，
    外部程序看到的剪贴板就还是原来那一份。

    返回 None 表示剪贴板被别的程序占着，根本没打开——这时调用方
    应当放弃本次取词，而不是当作「剪贴板是空的」。
    """
    snap = []
    if not u32.OpenClipboard(None):
        return None
    try:
        fmt = 0
        while True:
            fmt = u32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            if fmt >= CF_PRIVATEFIRST and fmt <= CF_PRIVATELAST:
                continue
            if fmt >= CF_GDIOBJFIRST and fmt <= CF_GDIOBJLAST:
                continue
            if fmt == CF_OWNERDISPLAY or fmt in (CF_DSPBITMAP,
                                                 CF_DSPMETAFILEPICT,
                                                 CF_DSPENHMETAFILE):
                continue
            h = u32.GetClipboardData(fmt)
            if not h:
                continue

            if fmt in _CLONE_CF:
                cp = _clone_gdi(fmt, h)
                if cp:
                    snap.append((fmt, "h", cp))
                continue

            # 其余按内存块拷字节。GlobalSize 对某些格式会返回 0，
            # 那就放弃这一个，不影响别的格式。
            size = k32.GlobalSize(h)
            if not size:
                continue
            p = k32.GlobalLock(h)
            if not p:
                continue
            try:
                snap.append((fmt, "b", ctypes.string_at(p, size)))
            finally:
                k32.GlobalUnlock(h)
    finally:
        u32.CloseClipboard()
    return snap


def buf_put(fmt, blob):
    """往**已经打开**的剪贴板里放一段内存块。

    调用方负责 OpenClipboard/EmptyClipboard。GlobalAlloc 成功后
    句柄交给系统，不要自己释放。
    """
    if blob is None:
        return False
    try:
        h = k32.GlobalAlloc(GMEM_MOVEABLE, len(blob))
        if not h:
            return False
        p = k32.GlobalLock(h)
        if not p:
            return False
        try:
            ctypes.memmove(p, blob, len(blob))
        finally:
            k32.GlobalUnlock(h)
        return bool(u32.SetClipboardData(fmt, h))
    except Exception:
        return False


def clipboard_restore(snap):
    """把 clipboard_snapshot 拍下来的东西原样写回剪贴板。

    关键约束：**宁可不动剪贴板，也绝不把它清空。**
    清空是不可逆的（用户刚复制的图/文件列表就永久没了），
    而「不动」最坏情况只是残留着 Ctrl+C 取到的那段文字。
    所以先检查快照里有没有能写回的格式，一个都写不进去就干脆别碰。
    """
    if not snap:
        return False

    # 先判断有没有可写的。全是解不了的私有格式就别白折腾了。
    writable = [x for x in snap if x[1] == "b" or x[2]]
    if not writable:
        return False

    for _ in range(6):
        if not u32.OpenClipboard(None):
            time.sleep(0.02)
            continue
        try:
            u32.EmptyClipboard()
            ok_any = False
            for fmt, kind, val in snap:
                if kind == "b":
                    if buf_put(fmt, val):
                        ok_any = True
                    continue
                # 句柄是本进程克隆的副本。SetClipboardData 成功后
                # 所有权归系统，不能自己删；失败才回收，免得泄漏。
                if u32.SetClipboardData(fmt, val):
                    ok_any = True
                else:
                    _free_clone(fmt, val)
            return ok_any
        finally:
            u32.CloseClipboard()
    return False


def clipboard_has_image():
    """剪贴板里现在有没有图。判断的是「有没有画面内容」，不是「有没有文本」。"""
    if not u32.OpenClipboard(None):
        return None
    try:
        fmt = 0
        seen = set()
        while True:
            fmt = u32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            seen.add(fmt)
    finally:
        u32.CloseClipboard()
    return (CF_DIB in seen) or (CF_DIBV5 in seen) or (CF_BITMAP in seen)


def clipboard_selected_text(restore=True, wait=0.13, snapshot=None):
    """通用兜底：模拟 Ctrl+C 取选中文字，取完把剪贴板还原成原样。

    历史坑（2026-12-13 实测复现）
    --------------------------
    旧实现还原时只保存了 CF_UNICODETEXT。剪贴板里是图的时候
    （用户刚截图、刚复制图片），get_text() 读到 None，代码就认为
    「原本什么都没有」，然后执行 clipboard_set_text(None)——
    那是 EmptyClipboard 之后再不放任何东西，图就永久没了。
    表现为「搜狗截图有时候进不了剪贴板」：其实是写进去了，
    又被我们这边清掉了。

    现在的做法（三道闸）
    ------------------
    1. 拍全量快照（clipboard_snapshot），不只看文本；
    2. 快照里只要有图，本次直接放弃取词，一次都不写剪贴板；
    3. 还原之前再查一遍当前剪贴板，已经是图就照样放弃还原——
       挡住「快照之后、还原之前」这几十毫秒里别人刚写进来的图。

    snapshot 参数允许调用方提前拍（趁鼠标还没松、成功率高一点）。
    """
    if restore and snapshot is None:
        snapshot = clipboard_snapshot()
        if snapshot is None:
            # 剪贴板被别的程序占着，拍不到就别冒险，本次不取词。
            return None

    # 闸门 2：本来就是图，不许动。
    if snapshot and any(f in (CF_DIB, CF_DIBV5, CF_BITMAP)
                        for f, _k, _v in snapshot):
        return None

    before = clipboard_seq()
    # 快照里原本的文本。用来区分「读到的是旧内容」还是「新复制进来的」。
    old_text = None
    for f, k, v in (snapshot or []):
        if f == CF_UNICODETEXT and k == "b":
            try:
                old_text = v.decode("utf-16-le").split("\x00")[0]
            except Exception:
                old_text = None
            break

    if not send_ctrl_c():
        return None

    # 轮询等文字出现。两个条件必须同时满足：
    #   1. 剪贴板版本号变过（证明有人写过，不是原来那份）；
    #   2. 读到非空文字，且不是快照里原来那份。
    #
    # 为什么不能只看版本号：程序复制时通常先 EmptyClipboard
    # （seq 立刻 +1），过几毫秒才 SetClipboardData（seq 再 +1）。
    # 一看到「seq 变了」就去读，正好卡在中间那个空档，
    # get_text() 返回 None——本轮就是栽在这里：记事本上实测
    # seq 从 11463 跳到 11467，那一刻剪贴板是空的，
    # 于是取词返回 None，划词翻译整条链静默失效。
    #
    # 为什么不能只读文本：原剪贴板里如果有旧文字，Ctrl+C 还没生效
    # 时读到的就是旧文字，等于把用户上一次复制的内容当成选中内容。
    deadline = time.time() + 0.9
    text = None
    while time.time() < deadline:
        time.sleep(0.02)
        if clipboard_seq() == before:
            continue                    # 还没人动过，继续等
        t = clipboard_get_text()
        if not t:
            continue                    # 版本变了但内容还没落地，再等
        if old_text is not None and t == old_text:
            continue                    # 还是旧内容，Ctrl+C 没生效
        text = t
        break

    # 等剪贴板稳定，避免把内容还原到半路
    time.sleep(wait)

    if restore and snapshot:
        # 闸门 3：这会儿剪贴板可能是别人刚写进去的图。
        # clipboard_has_image() 返回 None 表示读不到（被占用），
        # 读不到就不动，宁可不还原也不清空。
        if clipboard_has_image() is False:
            clipboard_restore(snapshot)

    if text is None:
        return None
    return text.strip() or None


def selected_text(x=None, y=None, allow_clipboard=True, snapshot=None,
                  require_caret=False):
    """先试无损的 UIA，再退到剪贴板。返回 (文本, 来源)。

    snapshot 是调用方提前拍好的剪贴板快照（趁鼠标刚松、还没人抢），
    没给就让 clipboard_selected_text 自己拍。

    require_caret=True 时，只有当前窗口确实有文本光标才允许走
    剪贴板兜底。这是给 CAD / 画图 / 游戏这类"根本没有文字可选"的
    界面上的保险 —— 见文件末尾 Ctrl+C 注入的说明。

    返回的"来源"可能是：
        uia / clipboard / no-caret / uipi / none
    其中 **uipi** 表示对面程序权限比本进程高，两条路都走不通。
    这一条必须让上层看见 —— 否则用户只会遇到"划了没反应"，
    而程序这边没有任何可解释的信息。
    """
    txt = uia_selected_text(x, y)
    if txt:
        return txt, "uia"

    # 权限闸：对面是提权程序时，UIA 只会还一个空壳（不报错），
    # Ctrl+C 也会被 UIPI 拦掉。与其白等 0.9 秒剪贴板超时，
    # 不如立刻把原因带回去。force（快捷键）也要检 —— 提权墙是硬的，
    # 用户主动按热键同样过不去，早点说实话比空转好。
    try:
        pt = wt.POINT(int(x or 0), int(y or 0))
        hwnd = u32.WindowFromPoint(pt) or 0
        hwnd = u32.GetAncestor(hwnd, GA_ROOT) or hwnd
        blocked, theirs = blocked_by_uipi(hwnd)
        if blocked:
            return None, "uipi:%s" % (level_name(theirs) if theirs else "更高")
    except Exception:
        pass

    if allow_clipboard:
        if require_caret and not has_text_caret():
            return None, "no-caret"
        txt = clipboard_selected_text(snapshot=snapshot)
        if txt:
            return txt, "clipboard"
    return None, "none"


# ------------------------------------------------------------------ 全局鼠标钩子

class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class MouseWatcher:
    """全局低级鼠标钩子。检测"拖选"和"双击选词"，识别后回调。

    callback(x, y, kind) 会在钩子线程里被调用，kind 为 'drag' 或 'dblclick'。
    """
    DRAG_MIN = 6          # 按下到松开的位移阈值，判定为拖选
    DBL_WINDOW = 0.42     # 双击间隔上限
    DBL_SLOP = 6          # 两次点击位置容差

    def __init__(self, callback, ignore_rect_getter=None,
                 on_outside_down=None, skip_exes=None, should_skip=None):
        self.callback = callback
        self.ignore_rect_getter = ignore_rect_getter or (lambda: [])
        # 「左键按下了」的旁路通知。回调只拿到坐标，到底算不算"点别处"
        # 交给主线程判——钩子线程里碰 Tk 的 winfo_x 之类迟早出事。
        # 有它是因为原来单击在钩子里是"丢弃"的（见 _on_up 的 else 分支），
        # 工具栏根本收不到"用户点别处了"这个信号，于是一直挂在最上层。
        self.on_outside_down = on_outside_down

        # 不取词的程序名单（exe 名，小写）。CAD / 画图 / 游戏这类界面里
        # 根本没有"可选的文字"，钩子却照样把它当划词，取词失败后
        # 还会往对方进程注入 Ctrl+C —— AutoCAD 收到 Ctrl+C 等于取消
        # 当前命令，画线画一半就断。名单是最直接的一道闸。
        # 用 normalize 统一格式：用户填 "CAD" 也能认。
        self.skip_exes = normalize_exe_list(skip_exes)
        # 需要动态判断时（比如"只在前台是文本类程序时才取词"），
        # 也可以挂一个函数，返回 True 表示这个窗口不要碰。
        self.should_skip = should_skip

        # 🔴 钩子线程绝不能碰 Tk。
        # 原来 _ignored() 直接调 ignore_rect_getter()，而那个函数的实现
        # 是 popup.rects() / toolbar.rects()，内部是 winfo_x() 这类 Tk 调用。
        # 主线程空闲时它侥幸不报错（实测 0ms），可主线程一旦在抓玻璃、
        # 截图 BitBlt、或者主循环还没跑起来，这行就会抛
        # "main thread is not in main loop" 或者干脆阻塞（实测卡过 1.1 秒）。
        # 低级鼠标钩子的回调必须在 LowLevelHooksTimeout（默认 300ms）内
        # 返回，超时系统就把钩子判成无响应、跳过甚至摘掉，鼠标事件随之丢。
        # 所以：矩形由主线程算好塞进来，钩子只读一个不可变的 list。
        self._rects = []
        self._rects_lock = threading.Lock()

        self._hook = None
        self._cb = None
        self._thread = None
        self._running = False
        self._down = None
        self._down_hwnd = 0
        self._down_skip = False
        self._last_up = None
        self._busy_until = 0.0

    # -- 主线程侧：把当前要跳过的矩形推给钩子
    def set_ignore_rects(self, rects):
        """由 Tk 主线程调用。钩子线程只读这份快照。"""
        with self._rects_lock:
            self._rects = list(rects or [])

    def _snapshot_rects(self):
        with self._rects_lock:
            return self._rects

    # -- 忽略自身窗口区域（避免点浮窗时又触发）
    def _ignored(self, x, y):
        """(x, y) 是否落在工具栏/浮窗上。纯内存判断，不碰 Tk。"""
        for rect in self._snapshot_rects():
            try:
                l, t, r, b = rect
                if l <= x <= r and t <= y <= b:
                    return True
            except Exception:
                continue
        return False

    def _is_skipped(self, hwnd):
        """这个窗口所属程序是不是"别碰"的那一类。"""
        if self.should_skip is not None:
            try:
                if self.should_skip(hwnd):
                    return True
            except Exception:
                pass
        if self.skip_exes:
            name = exe_name_of(hwnd)
            if name and name in self.skip_exes:
                return True
        return False

    def suppress(self, seconds=1.2):
        """程序自己发按键/点窗口时，短暂静音。"""
        self._busy_until = time.time() + seconds

    def _proc(self, nCode, wParam, lParam):
        try:
            if nCode == 0:
                ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                x, y = ms.pt.x, ms.pt.y
                # 忽略注入事件（flags bit0 = 注入，bit1 = 来自下层）
                injected = bool(ms.flags & 0x01)
                now = time.time()

                if wParam == WM_LBUTTONDOWN:
                    if not injected:
                        self._down = (x, y, now)
                        # 记下按下那一刻「鼠标底下那个窗口」，松手时比对。
                        # 截图工具框选会把全屏遮罩切成前台，句柄就变了。
                        #
                        # ⚠ 这里原来记的是 GetForegroundWindow()，是个坑：
                        # 低级鼠标钩子是在系统把点击投递出去**之前**被调的，
                        # 那一刻前台往往还是"上一个程序"。用户从别的窗口切到
                        # 微信/浏览器、鼠标还没松就先拖一下，按下时记的是旧
                        # 窗口、松手时读到的已经是新窗口，两边不等 → 被下面
                        # "前台换过=框选截图"那条规则静默丢弃，表现就是
                        # 「在微信里划词没反应」，而同一段文字在记事本里正常。
                        #
                        # WindowFromPoint 问的是坐标底下真实属于谁，跟焦点
                        # 转移的时序无关。上溯到根窗口，因为命中的常是子控件。
                        try:
                            pt = wt.POINT(int(x), int(y))
                            h = u32.WindowFromPoint(pt) or 0
                            h = u32.GetAncestor(h, GA_ROOT) or h
                            self._down_hwnd = h
                        except Exception:
                            try:
                                self._down_hwnd = u32.GetForegroundWindow() or 0
                            except Exception:
                                self._down_hwnd = 0
                        # 在按下这一刻就问一次"这程序要不要碰"，结果存起来。
                        # 为什么不在 _on_up 里问：一次 OpenProcess 虽说只有
                        # 零点几毫秒，但挂在钩子上就是每次都做，而且松手是
                        # 用户最密集的操作（CAD 里一根线要按两次），能省则省。
                        # 进程名有 TTL 缓存，这里不会频繁跨进程。
                        self._down_skip = self._is_skipped(self._down_hwnd)
                        # 旁路通知：按下的瞬间就报上去，不等松手。
                        # 点别处取消选区时用户根本不会"拖动"，只在松手前
                        # 挪几像素，靠 _on_up 那套 drag/dblclick 判定永远
                        # 收不到信号——工具栏就那样一直挂在最上层。
                        # 用 down 而不是 up：按下即收，手感更跟手，
                        # 也避免"按下→拖出一段新的选区"时旧工具栏还盖着。
                        if now >= self._busy_until and self.on_outside_down:
                            try:
                                self.on_outside_down(x, y)
                            except Exception:
                                pass
                elif wParam == WM_LBUTTONUP:
                    if not injected and self._down and now >= self._busy_until:
                        self._on_up(x, y, now)
                elif wParam == WM_RBUTTONUP:
                    if not injected:
                        self._down = None
        except Exception:
            pass
        return u32.CallNextHookEx(None, nCode, wParam, lParam)

    def _on_up(self, x, y, now):
        dx, dy, t = self._down
        self._down = None
        down_hwnd, self._down_hwnd = self._down_hwnd, 0
        down_skip, self._down_skip = self._down_skip, False

        if self._ignored(x, y):
            self._last_up = None
            return

        # 黑名单闸门：这个程序里根本选不中文字（CAD 图形区、看图、游戏…），
        # 放过去的唯一后果是取词失败 → 往它进程里注入 Ctrl+C。
        # AutoCAD 的 Ctrl+C 是 COPYCLIP，命令执行中收到就等于取消，
        # 用户看到的就是"线画一段就被打断"。在这里掐掉，一次都不注入。
        if down_skip:
            self._last_up = None
            return

        dist = ((x - dx) ** 2 + (y - dy) ** 2) ** 0.5
        is_drag = dist >= self.DRAG_MIN

        # 前台窗口在按下到松开之间换过，说明这是框选截图（截图工具的
        # 全屏遮罩抢了前台），不是选文字。选文字时前台窗口不会变。
        if is_drag and down_hwnd:
            # 松手这一侧必须用和按下时**同一个问法**（坐标底下的窗口），
            # 不能一边 WindowFromPoint、一边 GetForegroundWindow：
            # 后者受焦点转移时序影响，混着用会造出一批莫名其妙的不相等，
            # 把正常的划词也一起丢掉。
            try:
                pt = wt.POINT(int(x), int(y))
                now_hwnd = u32.WindowFromPoint(pt) or 0
                now_hwnd = u32.GetAncestor(now_hwnd, GA_ROOT) or now_hwnd
            except Exception:
                now_hwnd = down_hwnd
            if now_hwnd and now_hwnd != down_hwnd:
                self._last_up = None
                return

        is_dbl = False
        if not is_drag and self._last_up:
            lx, ly, lt = self._last_up
            if (now - lt) <= self.DBL_WINDOW and \
               abs(x - lx) <= self.DBL_SLOP and abs(y - ly) <= self.DBL_SLOP:
                is_dbl = True

        if is_drag:
            self._last_up = None
            self._fire(x, y, "drag")
        elif is_dbl:
            self._last_up = None
            self._fire(x, y, "dblclick")
        else:
            self._last_up = (x, y, now)

    def _fire(self, x, y, kind):
        self._busy_until = time.time() + 0.35
        try:
            self.callback(x, y, kind)
        except Exception:
            pass

    def start(self):
        if self._running:
            return True
        self._cb = HOOKPROC(self._proc)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        for _ in range(40):
            if self._hook:
                self._running = True
                return True
            time.sleep(0.02)
        return False

    def _loop(self):
        self._hook = u32.SetWindowsHookExW(
            WH_MOUSE_LL, ctypes.cast(self._cb, ctypes.c_void_p), None, 0)
        if not self._hook:
            return
        msg = wt.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))

    def stop(self):
        self._running = False
        if self._hook:
            try:
                u32.UnhookWindowsHookEx(self._hook)
            except Exception:
                pass
            self._hook = None


# ------------------------------------------------------------------ 全局热键

class HotkeyListener:
    """在独立线程里 RegisterHotKey + 消息循环。

    支持形如 'alt+t'、'ctrl+shift+d'、'f9' 的组合。
    """
    MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x0001, 0x0002, 0x0004, 0x0008
    WM_HOTKEY = 0x0312

    VK = {**{chr(c): c for c in range(0x41, 0x5B)},
          **{str(d): 0x30 + d for d in range(10)},
          **{"f%d" % i: 0x6F + i for i in range(1, 13)},
          "space": 0x20, "tab": 0x09}

    def __init__(self, callback):
        self.callback = callback
        self._thread = None
        self._tid = None
        self._id = 0xB001
        self._spec = None
        # 真实注册结果。start() 起来线程就 return True 是靠不住的：
        # RegisterHotKey 在子线程里跑，失败只会把 _tid 置 None 就退出，
        # 调用方看到 True 便以为"注册成功"，日志假绿、用户按了没反应。
        # 用事件把子线程的真实结果同步回来。
        self._ready = threading.Event()
        self._reg_ok = False
        self._reg_err = 0

    @classmethod
    def parse(cls, spec):
        mods = 0
        vk = None
        for part in (spec or "").lower().replace(" ", "").split("+"):
            if part in ("alt",):
                mods |= cls.MOD_ALT
            elif part in ("ctrl", "control"):
                mods |= cls.MOD_CONTROL
            elif part == "shift":
                mods |= cls.MOD_SHIFT
            elif part in ("win", "super", "meta"):
                mods |= cls.MOD_WIN
            elif part in cls.VK:
                vk = cls.VK[part]
            elif len(part) == 1:
                vk = ord(part.upper())
        if vk is None or mods == 0:
            return None
        return mods, vk

    def start(self, spec):
        self.stop()
        parsed = self.parse(spec)
        if not parsed:
            return False
        mods, vk = parsed
        self._spec = spec
        self._reg_ok = False
        self._reg_err = 0
        self._ready.clear()
        self._thread = threading.Thread(target=self._loop, args=(mods, vk), daemon=True)
        self._thread.start()
        # 等子线程把 RegisterHotKey 的真实结果带回来再回答，
        # 超时（1.5s）按失败处理——宁可报"被占用"，也不能假绿。
        if not self._ready.wait(1.5):
            return False
        return self._reg_ok

    def last_error(self):
        """上一次 start() 的失败原因。1409 = 已被其它程序占用。"""
        return self._reg_err

    def _loop(self, mods, vk):
        self._tid = k32.GetCurrentThreadId()
        # 必须用 use_last_error=True 的句柄，windll 默认读不到错误码
        ok = bool(_u32_err.RegisterHotKey(None, self._id, mods, vk))
        if not ok:
            try:
                self._reg_err = ctypes.get_last_error()
            except Exception:
                self._reg_err = 0
            self._reg_ok = False
            self._tid = None
            self._ready.set()
            return
        self._reg_ok = True
        self._ready.set()
        msg = wt.MSG()
        try:
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == self.WM_HOTKEY and msg.wParam == self._id:
                    try:
                        self.callback()
                    except Exception:
                        pass
        finally:
            try:
                u32.UnregisterHotKey(None, self._id)
            except Exception:
                pass
            self._tid = None

    def stop(self):
        if self._tid:
            try:
                u32.PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        self._tid = None


# ------------------------------------------------------------------ 前景窗口

def foreground_title():
    h = u32.GetForegroundWindow()
    if not h:
        return ""
    n = u32.GetWindowTextLengthW(h)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    u32.GetWindowTextW(h, buf, n + 1)
    return buf.value


def foreground_window():
    """当前前台窗口句柄。拿不到返回 0。

    用来识别「拖选是在选文字」还是「拖选是在框截图」：
    截图工具一开始框选就会把全屏遮罩切到前台，窗口句柄会变。
    """
    try:
        return u32.GetForegroundWindow() or 0
    except Exception:
        return 0


# ------------------------------------------------------------------ 窗口样式

u32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
u32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, wt.LONG]
u32.GetWindowLongW.restype = wt.LONG
u32.SetWindowLongW.restype = wt.LONG
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
gdi32.CreateRoundRectRgn.restype = wt.HANDLE
u32.SetWindowRgn.argtypes = [wt.HWND, wt.HANDLE, wt.BOOL]

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008


def hwnd_of_tk(widget):
    """Tk 顶层控件的真实 HWND（沿父链上溯）。"""
    h = widget.winfo_id()
    for _ in range(5):
        p = u32.GetParent(h)
        if not p:
            break
        h = p
    return h


def set_no_activate(hwnd, toolwindow=True):
    """让窗口永不抢焦点（点它不激活），同时不出现在任务栏。"""
    style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    style |= WS_EX_NOACTIVATE
    if toolwindow:
        style |= WS_EX_TOOLWINDOW
    u32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    return style


def set_round_region(hwnd, w, h, radius=10):
    """圆角窗口区域。region 交给系统管理，不要手动 delete。"""
    try:
        rgn = gdi32.CreateRoundRectRgn(0, 0, int(w) + 1, int(h) + 1,
                                       int(radius) * 2, int(radius) * 2)
        if rgn:
            u32.SetWindowRgn(hwnd, rgn, True)
            return True
    except Exception:
        pass
    return False


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def work_area(x, y):
    """返回鼠标所在显示器的工作区 (left, top, right, bottom)，已排除任务栏。"""
    pt = wt.POINT(int(x), int(y))
    MONITOR_DEFAULTTONEAREST = 2
    hmon = u32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return (0, 0, u32.GetSystemMetrics(0), u32.GetSystemMetrics(1))
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return (0, 0, u32.GetSystemMetrics(0), u32.GetSystemMetrics(1))
    r = mi.rcWork
    return (r.left, r.top, r.right, r.bottom)
