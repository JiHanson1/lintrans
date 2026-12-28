# -*- coding: utf-8 -*-
"""管理员权限：以提权身份重启，以及开机时的静默提权自启。

为什么需要（2026-12-28 实测）
---------------------------
WorkBuddy 桌面版以管理员权限运行（完整性级别 0x3000），划词翻译是普通
权限（0x2000）。Windows 的 UIPI 会把跨权限的可访问性树直接砍掉：

    管理员进程读 WorkBuddy → 475 个控件，UIA 完全可用
    普通进程读 WorkBuddy   → 1 个空壳根节点，什么都读不到

而且是**静默**读不到：不抛异常、不报错，就给个空壳。UIA 拿到 None
退到剪贴板，Ctrl+C 又被 UIPI 拦（不对提权窗口投递按键），剪贴板里
永远等不到内容。用户只看到"划词没反应"。

解法只有一条：自己也提权。这里提供两个入口 ——
  ① relaunch_elevated()：用户手动点托盘菜单，走 UAC 弹窗确认；
  ② 计划任务（task_*）：开机自启时以 HIGHEST 运行，**不弹 UAC**。

为什么开机自启不能用 Run 键
--------------------------
HKCU\\...\\Run 里的项是 explorer 用**当前用户令牌**拉起来的，
天然就是普通权限，没有任何办法让它提权。要静默提权只能用计划任务
（最高权限），它是任务计划服务拉起来的，不经过 UAC。

所以策略是：**提权状态下自启走计划任务，普通状态下退回 Run 键**。
两者不能同时存在，否则开机起两次、互相杀，抖得很明显。

为什么用 COM 而不是 schtasks.exe
--------------------------------
① schtasks 是外部进程，带出来一串控制台窗口闪烁和本地化输出的解析问题
   （中文系统的报错文本没法稳定匹配）；
② COM 直接拿 HRESULT，失败原因分得清（权限不足 / 已存在 / 服务不可用）；
③ 不用管 schtasks 的参数拼接与引号转义 —— 路径里有空格时最容易出错。
"""
import os
import sys

from . import win32 as W

# 任务名用 ASCII，跟 autostart.VALUE_NAME 区分开，避免和 Run 键混淆
TASK_NAME = "LinTrans-Elevated"

# 计划任务的登录类型 / 运行级别
TASK_LOGON_INTERACTIVE_TOKEN = 3
TASK_RUNLEVEL_HIGHEST = 1
TASK_CREATE_OR_UPDATE = 6
TASK_STATE_DISABLED = 1


def is_elevated():
    """本进程是否以管理员身份运行。"""
    return W.is_elevated()


def target_command():
    """要启动的完整命令行（带引号，路径可能含空格）。"""
    if getattr(sys, "frozen", False):
        return '"%s"' % sys.executable
    py = sys.executable
    d, _ = os.path.split(py)
    pw = os.path.join(d, "pythonw.exe")
    exe = pw if os.path.exists(pw) else py
    here = os.path.dirname(os.path.abspath(__file__))
    run_py = os.path.abspath(os.path.join(here, os.pardir, "run.py"))
    return '"%s" "%s"' % (exe, run_py)


def split_target():
    """把 target_command() 拆成 (exe 路径, 参数串)，计划任务要分开填。"""
    if getattr(sys, "frozen", False):
        return sys.executable, ""
    py = sys.executable
    d, _ = os.path.split(py)
    pw = os.path.join(d, "pythonw.exe")
    exe = pw if os.path.exists(pw) else py
    here = os.path.dirname(os.path.abspath(__file__))
    run_py = os.path.abspath(os.path.join(here, os.pardir, "run.py"))
    return exe, '"%s"' % run_py


def relaunch_elevated():
    """以管理员身份重新启动自己。返回 (是否已发起, 说明)。

    成功发起后**本进程应当立刻退出** —— 新实例会在启动时接管
    （single.takeover 会杀掉旧进程），留着只会两个钩子抢剪贴板。
    所以这里不负责退出，由调用方决定。

    用户点"否"时 ShellExecute 返回 1223（ERROR_CANCELLED），
    这不是错误，是用户的明确选择，要如实区分开。
    """
    if is_elevated():
        return True, "已经是管理员权限"

    exe, params = split_target()
    try:
        import ctypes
        # ShellExecuteW 的 hwnd 参数用 0 即可；"runas" 触发 UAC
        r = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params or None, None, 1)
    except Exception as e:
        return False, "%s" % e

    # ShellExecuteW 返回值 > 32 才算成功
    if r > 32:
        return True, "已发起提权启动"
    if r == 1223:
        return False, "用户取消了 UAC 授权"
    if r == 5:
        return False, "系统拒绝了提权请求（错误码 5）"
    return False, "提权启动失败（错误码 %s）" % r


# ------------------------------------------------------------------ 计划任务

def _scheduler():
    """连上任务计划服务。失败返回 (None, 原因)。"""
    try:
        import pythoncom
        import win32com.client
    except Exception as e:
        return None, "缺少 pywin32：%s" % e
    try:
        pythoncom.CoInitialize()
    except Exception:
        pass
    try:
        svc = win32com.client.Dispatch("Schedule.Service")
        svc.Connect()
        return svc, ""
    except Exception as e:
        return None, "连不上任务计划服务：%s" % e


def task_exists():
    """计划任务是否已注册。"""
    svc, err = _scheduler()
    if not svc:
        return False
    try:
        root = svc.GetFolder("\\")
        root.GetTask(TASK_NAME)
        return True
    except Exception:
        return False


def task_create():
    """注册开机自启的计划任务，以最高权限运行。

    需要**当前进程已经是管理员**：给任务设"最高权限"本身就要提权，
    普通权限下服务会拒绝。所以这个函数只在已提权时调用。

    用 ONLOGON 触发器 + 交互式令牌：
    - ONLOGON：用户登录就跑，跟 Run 键同一时机；
    - InteractiveToken + 不存密码：不需要用户输密码，也不会因为
      改密码而失效（这两点是"存密码"方案最常见的翻车点）。
    """
    if not is_elevated():
        return False, "需要管理员权限才能注册提权自启（当前是普通权限）"

    svc, err = _scheduler()
    if not svc:
        return False, err

    try:
        root = svc.GetFolder("\\")
        task = svc.NewTask(0)

        # 注册信息：作者与描述，出问题时用户能在任务计划里认出来
        task.RegistrationInfo.Author = "划词翻译"
        task.RegistrationInfo.Description = (
            "开机以管理员身份启动划词翻译。"
            "需要它才能在同样以管理员运行的程序里划词取词。")

        # 最高权限 —— 这是整个功能的重点，不然跟 Run 键没区别
        task.Principal.RunLevel = TASK_RUNLEVEL_HIGHEST
        task.Principal.LogonType = TASK_LOGON_INTERACTIVE_TOKEN

        # 登录时触发
        task.Triggers.Create(9)      # 9 = TASK_TRIGGER_LOGON
        task.Triggers.Item(1).Enabled = True

        exe, params = split_target()
        action = task.Actions.Create(0)   # 0 = TASK_ACTION_EXEC
        action.Path = exe
        if params:
            action.Arguments = params
        action.WorkingDirectory = os.path.dirname(exe)

        # 设置：别因为"拔了电源"就不启动
        task.Settings.DisallowStartIfOnBatteries = False
        task.Settings.StopIfGoingOnBatteries = False
        # 已经有实例在跑时，不要并行再起一个（会互相抢钩子）
        task.Settings.MultipleInstances = 3   # TASK_INSTANCES_IGNORE_NEW
        # 别设执行时限：这是常驻程序，不是批处理
        task.Settings.ExecutionTimeLimit = "PT0S"
        task.Settings.Enabled = True

        root.RegisterTaskDefinition(
            TASK_NAME, task, TASK_CREATE_OR_UPDATE,
            None, None, TASK_LOGON_INTERACTIVE_TOKEN)
        return True, target_command()
    except Exception as e:
        return False, "%s" % e


def task_delete():
    """删掉计划任务。不存在也算成功（目标状态已达成）。"""
    svc, err = _scheduler()
    if not svc:
        return False, err
    try:
        root = svc.GetFolder("\\")
        root.DeleteTask(TASK_NAME, 0)
        return True, ""
    except Exception as e:
        # 任务不存在时 COM 抛的是 -2147024894（0x80070002
        # ERROR_FILE_NOT_FOUND），消息文本随系统语言变（中文是"发生意外。"，
        # 完全看不出是"找不到"），所以只能按 HRESULT 数值认。
        # 认不出来就当"本来就没有" —— 删一个不存在的东西，目标状态已达成，
        # 报失败只会让"关闭自启"这个动作看起来坏了。
        text = str(e)
        if ("-2147024894" in text or "80070002" in text
                or "-2147216616" in text or "找不到" in text):
            return True, "本来就没有"
        # 连不上 / 权限不足这类才是真失败
        return False, text


def task_matches_current():
    """已注册的任务是否指向我现在这个 exe。

    exe 被挪到别的目录后，旧任务还指着老路径 —— 开机什么都不发生，
    界面上却显示"已开启"。跟 autostart 那边同样的坑，同样要能查出来。
    """
    svc, err = _scheduler()
    if not svc:
        return False
    try:
        root = svc.GetFolder("\\")
        t = root.GetTask(TASK_NAME)
        acts = t.Definition.Actions
        if acts.Count < 1:
            return False
        cur = (acts.Item(1).Path or "").strip().lower()
        want, _ = split_target()
        return os.path.normcase(cur) == os.path.normcase(want.strip().lower())
    except Exception:
        return False
