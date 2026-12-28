# -*- coding: utf-8 -*-
"""朗读：调 Windows 自带的 SAPI，不装任何额外依赖。

坑：SAPI 的中文语音不一定装了（精简版系统常没有）。
所以先枚举一遍已安装的语音，中文缺了就退回默认语音——
读得难听总比点了没反应强，但要能把原因说清楚。
"""
import subprocess
import threading

_VOICE_CACHE = {}


def _run_ps(script, timeout=12):
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-WindowStyle", "Hidden", "-Command", script],
            capture_output=True, timeout=timeout,
            creationflags=0x08000000)
        return (p.stdout or b"").decode("utf-8", "ignore").strip()
    except Exception:
        return ""


def voices():
    """已安装语音名列表。缓存，SAPI 枚举有点慢。"""
    if "list" in _VOICE_CACHE:
        return _VOICE_CACHE["list"]
    out = _run_ps("Add-Type -AssemblyName System.Speech;"
                  "(New-Object System.Speech.Synthesis.SpeechSynthesizer)"
                  ".GetInstalledVoices()|"
                  "ForEach-Object{$_.VoiceInfo.Name}")
    lst = [x.strip() for x in out.splitlines() if x.strip()]
    _VOICE_CACHE["list"] = lst
    return lst


def pick_voice(lang="zh"):
    """按语言挑一个能用的语音。挑不到返回空串（走系统默认）。"""
    lst = voices()
    if not lst:
        return ""
    base = (lang or "zh").split("-")[0].lower()
    want = {"zh": ("huihui", "yaoyao", "kangkang", "chinese", "中文", "zh"),
            "en": ("zira", "david", "mark", "english", "en")}.get(base, ())
    low = [(v, v.lower()) for v in lst]
    for token in want:
        for name, lname in low:
            if token in lname:
                return name
    # 没匹配上就别硬挑中文，退回第一个（至少能出声）
    return ""


def say(text, lang="zh", rate=0, async_=True):
    """朗读。返回 (是否成功, 说明)。

    async_=True 时立刻返回，念多久不占用 UI 线程。
    """
    text = (text or "").strip()
    if not text:
        return False, "没有可朗读的文字"
    if len(text) > 900:
        text = text[:900]

    voice = pick_voice(lang)
    esc = text.replace("'", "''")
    sel = ("$s.SelectVoice('%s');" % voice.replace("'", "''")) if voice else ""
    script = ("Add-Type -AssemblyName System.Speech;"
              "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
              "%s$s.Rate=%d;$s.Volume=100;$s.Speak('%s');" % (sel, int(rate), esc))

    def run():
        _run_ps(script, timeout=180)

    if async_:
        threading.Thread(target=run, daemon=True).start()
        return True, voice
    run()
    return True, voice


def diagnose():
    """给设置页看的自检：有哪些语音，中文有没有。"""
    lst = voices()
    zh = [v for v in lst if pick_voice("zh") and v == pick_voice("zh")]
    return {
        "count": len(lst),
        "voices": lst,
        "zh_ok": bool(pick_voice("zh")),
        "zh_voice": pick_voice("zh"),
    }
