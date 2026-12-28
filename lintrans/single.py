# -*- coding: utf-8 -*-
"""单实例 + 版本接替。

解决的实际问题
--------------
用户更新程序时，旧版还在托盘里跑着。两个进程各装一个全局鼠标钩子、
各自操作剪贴板，于是"明明换了新包却没变好"——新版被旧版拖着。

所以这里做「**后启动的赢**」：
    新实例启动 -> 找同名的其他实例 -> 比 exe 的修改时间
    - 自己更新（或一样新）-> 让旧的退出，自己接管
    - 自己更旧          -> 说明已经有个新版在跑，本进程直接退出

为什么用修改时间而不是版本号
--------------------------
项目里没有版本号，硬塞一个好维护。exe 是重新编译的，mtime 天然递增，
对"更新后顶掉旧版"这个场景足够，也不会出现手写版本号忘了改的情况。

为什么可以直接结束进程
--------------------
全局钩子挂在进程上，进程一死，Windows 自动把钩子摘掉；
剪贴板是系统对象，占用者退出即释放。不会留下野钩子。

对没有本模块的旧版（比如已经发出去的 lt-dist4）同样有效：
旧版不会主动退出，那就直接结束它。
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

k32 = ctypes.windll.kernel32
u32 = ctypes.windll.user32

MUTEX_NAME = "Local\\LinTrans.SingleInstance.v1"
ERROR_ALREADY_EXISTS = 183
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

k32.CreateMutexW.restype = wt.HANDLE
k32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
k32.Process32FirstW.restype = wt.BOOL
k32.Process32NextW.restype = wt.BOOL
k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.TerminateProcess.restype = wt.BOOL
k32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.QueryFullProcessImageNameW.restype = wt.BOOL
k32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def _self_exe():
    """当前 exe 的绝对路径与文件名。

    打包后 sys.executable 是 exe 本身；源码态是 python.exe，
    这时按脚本所在目录认，且不做杀进程（免得误伤别的 python 程序）。
    """
    if getattr(sys, "frozen", False):
        p = os.path.abspath(sys.executable)
        return p, os.path.basename(p).lower()
    return "", ""


def _proc_path(pid):
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(1024)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value
        return ""
    finally:
        k32.CloseHandle(h)


def _enum_procs():
    """返回 [(pid, ppid, exe文件名小写)]。"""
    out = []
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return out
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append((e.th32ProcessID, e.th32ParentProcessID,
                        (e.szExeFile or "").lower()))
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return out


def _kill(pid):
    h = k32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not h:
        return False
    try:
        return bool(k32.TerminateProcess(h, 1))
    finally:
        k32.CloseHandle(h)


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def takeover(log=None):
    """清掉同名旧实例。返回 (proceed, note)。

    proceed=False 表示已有一个**更新**的实例在跑，本进程应当退出。
    """
    log = log or (lambda s: None)
    me = os.getpid()
    my_path, my_name = _self_exe()

    # 源码态不做接管：sys.executable 是 python.exe，按名字找会把
    # 机器上所有 python 进程都当成"旧实例"打掉，太危险。
    if not my_name:
        log("源码态：跳过实例接管")
        return True, "dev"

    procs = _enum_procs()
    my_ppid = 0
    for pid, ppid, name in procs:
        if pid == me:
            my_ppid = ppid
            break

    my_mtime = _mtime(my_path)
    killed, newer = [], None

    for pid, ppid, name in procs:
        if pid == me or pid == my_ppid or pid <= 4:
            continue
        if name != my_name:
            continue
        other = _proc_path(pid)
        # 拿不到路径又不等于自己，按同名处理（老版本可能已退出）
        if other and os.path.normcase(other) == os.path.normcase(my_path):
            # 同一个文件：可能是自己的一瞬间重入，杀掉没关系
            pass
        if other and _mtime(other) > my_mtime + 1:
            newer = other
            break
        if _kill(pid):
            killed.append(pid)
            log("已结束旧实例 pid=%d %s" % (pid, other or name))

    if newer:
        log("已有更新的实例在跑：%s" % newer)
        return False, newer

    # 等旧进程真的没了，钩子和剪贴板才彻底松手。
    #
    # 注意 onefile 的一个实例是**父子两个进程**（bootloader 解包父 +
    # 运行 Python 的子）。TerminateProcess 不带 /T，只杀单个；先杀父的话
    # 子会成孤儿继续活着，照样霸占钩子和剪贴板。所以这里复查时
    # 发现残留就再杀一轮，直到干净或超时。
    for i in range(40):
        alive = [(p, _pp) for p, _pp, n in _enum_procs()
                 if n == my_name and p not in (me, my_ppid)]
        if not alive:
            break
        if i in (0, 6, 14, 26):          # 前几次等它自然退，之后强制
            for p, _pp in alive:
                if _kill(p):
                    log("复查清理残留 pid=%d" % p)
        time.sleep(0.05)

    left = [p for p, _pp, n in _enum_procs()
            if n == my_name and p not in (me, my_ppid)]
    if left:
        log("!! 仍有 %d 个同名进程没清掉：%s" % (len(left), left))

    return True, "killed=%d" % len(killed)


class InstanceLock:
    """占住命名互斥体，防止两个实例同时初始化。

    接管是"先杀再占"，中间有空档；互斥体让这个空档不至于被
    两个同时双击的进程一起钻过去。
    """

    def __init__(self, name=MUTEX_NAME):
        self.name = name
        self.handle = None
        self.duplicate = False

    def acquire(self, wait=1.5):
        deadline = time.time() + wait
        while True:
            h = k32.CreateMutexW(None, False, self.name)
            err = k32.GetLastError()
            if not h:
                return False
            if err != ERROR_ALREADY_EXISTS:
                self.handle = h
                self.duplicate = False
                return True
            # 名字已被占：可能是刚被杀掉的旧进程还没释放，等一下重试
            k32.CloseHandle(h)
            if time.time() >= deadline:
                self.duplicate = True
                return False
            time.sleep(0.05)

    def release(self):
        if self.handle:
            try:
                k32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None
