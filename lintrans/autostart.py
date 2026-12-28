# -*- coding: utf-8 -*-
"""开机自启开关。写当前用户的 Run 键，不需要管理员权限。

为什么走注册表而不是启动文件夹
------------------------------
① 启动文件夹要建 .lnk，得走 COM（IShellLink 或 win32com），打包时多一份
   依赖，PyInstaller 漏收就是静默失败；
② .lnk 存的是 target 路径，exe 换个位置还得重建快捷方式，容易忘；
③ 注册表 Run 一个字符串就完事，读回来是原样，校验和修复都简单。

为什么只用 HKCU 不用 HKLM
-------------------------
HKLM 需要管理员权限。普通权限下写 HKLM 会抛 PermissionError，用户看到
的是"勾了但没生效"，比不做还糟。而且"我这个用户开机要它起来"，语义上
本来就该写 HKCU。
"""
import os
import sys

# 值名用 ASCII。注册表值名支持中文，但有些老工具/备份脚本读起来会乱码，
# 留一个稳定的技术标识更省事。界面上的名字另外管。
VALUE_NAME = "LinTrans"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _reg():
    """winreg 只有 Windows 有。拿不到就返回 None，调用方当"不支持"处理。"""
    try:
        import winreg
        return winreg
    except ImportError:
        return None


def command():
    """开机时要执行的命令行。

    打包后 sys.executable 就是 exe 自己，直接引用。
    源码态用 pythonw.exe + run.py —— python.exe 会弹一个黑框，开机时
    屏幕上蹦一下很吓人，何况这程序本来就该安静地待在托盘里。
    """
    frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        exe = sys.executable
        return '"%s"' % exe

    py = sys.executable
    d, _ = os.path.split(py)
    pw = os.path.join(d, "pythonw.exe")
    exe = pw if os.path.exists(pw) else py
    # autostart.py 在 lintrans/ 下，run.py 在它上一级
    here = os.path.dirname(os.path.abspath(__file__))
    run_py = os.path.abspath(os.path.join(here, os.pardir, "run.py"))
    # 两个路径都可能含空格（C:\Program Files\...、C:\Users\Some One\...），
    # 必须各自加引号，否则注册表里存下来的命令行会被空格截断。
    return '"%s" "%s"' % (exe, run_py)


def read():
    """注册表里当前存的值；没有这一项就返回空串。"""
    wr = _reg()
    if not wr:
        return ""
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_READ) as k:
            try:
                v, _ = wr.QueryValueEx(k, VALUE_NAME)
                return v or ""
            except FileNotFoundError:
                return ""
    except OSError:
        return ""


def is_enabled():
    """注册表里有这一项，并且指向的正是我现在这个程序。

    为什么要比对路径：用户把 exe 从 dist\\ 挪到桌面太常见了，注册表里那条
    还指着旧路径。这时开关显示"已开启"、开机却什么都不发生 —— 最难查的
    那种故障。路径对不上就当没启用，让上层顺手修掉。
    """
    cur = read()
    if not cur:
        return False
    # 大小写不敏感：Windows 路径本来就不区分
    return cur.strip().lower() == command().strip().lower()


def apply(enabled):
    """按需写入或删除。返回 (是否成功, 说明文字)。

    说明文字在开启时是写进去的命令行，关闭时是空串，失败时是原因。
    """
    wr = _reg()
    if not wr:
        return False, "这个系统没有注册表，用不了开机自启"

    cmd = command()
    try:
        if enabled:
            with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, RUN_KEY, 0,
                                wr.KEY_SET_VALUE) as k:
                wr.SetValueEx(k, VALUE_NAME, 0, wr.REG_SZ, cmd)
            return True, cmd

        # 关掉：删这个值。值本来就不存在也算成功 —— 目标状态已经达成，
        # 不该因为"没东西可删"就报错。
        try:
            with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0,
                            wr.KEY_SET_VALUE) as k:
                wr.DeleteValue(k, VALUE_NAME)
        except FileNotFoundError:
            pass
        return True, ""
    except OSError as e:
        return False, "%s" % e


def sync(enabled):
    """让注册表反映配置。

    只在"该开却没开"或"该关却没关"时才动注册表，状态一致就什么都不做 ——
    启动时每次调用都不会多做一次写入。
    """
    if enabled:
        if is_enabled():
            return True, "已经是开启状态"
        return apply(True)
    if not read():
        return True, "本来就是关的"
    return apply(False)


# ------------------------------------------------------------------ 提权自启
#
# 上面那套 Run 键有个硬限制：它是 explorer 用**当前用户令牌**拉起来的，
# 天生普通权限，没有任何办法让它提权。而 WorkBuddy 这类程序以管理员
# 权限运行，普通权限的划词翻译在它里面读不到字（UIPI，见 win32 那节）。
#
# 所以：**已经提权时，自启改用计划任务（/RL HIGHEST），开机不弹 UAC**；
# 普通权限时仍用 Run 键（用户没打算提权，就别硬塞一个需要授权的任务）。
#
# 两者必须互斥 —— 同时存在会开机起两个，互相杀，抖得很明显。

def sync_elevated(enabled):
    """按当前权限决定用哪种自启方式，并清掉另一种。

    返回 (是否成功, 说明)。
    """
    from . import elevate

    raised = elevate.is_elevated()

    if raised:
        # 提权态：走计划任务，Run 键必须清掉（否则开机会起两个，
        # 一个提权一个不提权，互相杀，表现为开机后托盘图标闪两下）
        cleared = True
        if read():
            ok, _ = apply(False)
            cleared = ok

        if not enabled:
            ok, note = elevate.task_delete()
            return (ok and cleared), ("已关闭%s" % (
                "" if ok else "（计划任务删除失败：%s）" % note))

        # 已经有任务且指向当前 exe，就不必重建（每次启动都写一遍注册表
        # 会拖慢启动，还会把用户手动改过的设置冲掉）
        if elevate.task_exists() and elevate.task_matches_current():
            return cleared, "提权自启已是开启状态"

        ok, note = elevate.task_create()
        if not ok:
            # 计划任务建不出来（组策略禁用/权限异常）时退回 Run 键：
            # 至少让它开机起得来，只是没有提权 —— 比什么都不做要好，
            # 但必须如实说明"这次没提权"。
            auto_note = ""
            if not is_enabled():
                apply(True)
                auto_note = "，已退回普通自启（管理员程序里仍取不到词）"
            return False, "提权自启注册失败：%s%s" % (note, auto_note)
        return cleared, "已注册提权自启（开机不弹 UAC）"

    # 普通权限：计划任务用不了（建它本身就要提权），回到 Run 键
    stale = False
    try:
        if elevate.task_exists():
            # 有残留任务但当前不是提权态：留着它会开机起一个提权实例，
            # 跟本实例抢。删它也需要权限，删不掉就如实报。
            ok, _ = elevate.task_delete()
            stale = not ok
    except Exception:
        pass

    if not enabled:
        ok, _ = apply(False)
        note = "已关闭"
        if stale:
            note += "（有个提权自启任务删不掉，可能需要管理员权限）"
        return ok, note

    if is_enabled():
        ok, note = True, "已经是开启状态"
    else:
        ok, note = apply(True)
    if stale:
        note += " · 另有提权任务删不掉"
    return ok, note


def current_mode():
    """当前自启用的是哪种方式，给界面显示用。

    返回 "elevated" | "run" | "off" | "stale"（两种都有，会起两次）
    """
    try:
        from . import elevate
        has_task = elevate.task_exists()
    except Exception:
        has_task = False
    has_run = bool(read())

    if has_task and has_run:
        return "stale"
    if has_task:
        return "elevated"
    if has_run:
        return "run"
    return "off"
