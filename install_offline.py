# -*- coding: utf-8 -*-
"""离线引擎安装脚本。

在线引擎开箱即用。想要完全断网也能翻，跑这个脚本装 Argos Translate。

用法：
    python install_offline.py                # 装引擎 + 英/日/韩 ↔ 中
    python install_offline.py en zh ja       # 指定语言
    python install_offline.py --engine-only  # 只装引擎，不下载语言包

注意：Argos 的模型是「一对一」语言对，每个 100~300MB。
en↔zh 一个来回要装 en→zh 和 zh→en 两个包。
"""
import argparse
import os
import subprocess
import sys

# Argos 的可选语言（常用的几个，其余可在装好后用 --list 看）
LANGS = {
    "en": "英语", "zh": "中文", "ja": "日语", "ko": "韩语",
    "fr": "法语", "de": "德语", "es": "西班牙语", "ru": "俄语",
}

MIN_PY = (3, 8)


def say(msg):
    print(msg)
    sys.stdout.flush()


def check_python():
    if sys.version_info < MIN_PY:
        say("需要 Python %d.%d 以上，当前是 %s" % (
            MIN_PY[0], MIN_PY[1], sys.version.split()[0]))
        return False
    return True


def pip_install(pkgs):
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade"] + pkgs
    say("→ %s" % " ".join(cmd[3:]))
    try:
        r = subprocess.run(cmd)
        return r.returncode == 0
    except Exception as e:
        say("  pip 调用失败：%s" % e)
        return False


def install_engine():
    say("=== 1. 安装 Argos Translate 引擎 ===")
    try:
        import argostranslate.translate  # noqa: F401
        say("  已经装好了，跳过。")
        return True
    except Exception:
        pass

    # argostranslate 依赖 torch，体积不小（约 200MB+），第一次装会慢
    say("  这一步要下载 200MB 左右，会慢一些。")
    ok = pip_install(["argostranslate"])
    if not ok:
        say("  安装失败。可以手动试：")
        say("    %s -m pip install argostranslate" % sys.executable)
        return False

    try:
        import argostranslate.translate  # noqa: F401
        say("  引擎装好了。")
        return True
    except Exception as e:
        say("  装完了但导入失败：%s" % e)
        return False


def installed():
    """返回已装好的语言对集合，形如 {'en→zh', 'zh→en'}。"""
    try:
        from argostranslate import translate
        out = set()
        for lang in translate.get_installed_languages():
            for tr in lang.translations_to:
                out.add("%s→%s" % (tr.from_lang.code, tr.to_lang.code))
        return out
    except Exception:
        return set()


def pack_size(code):
    try:
        from argostranslate import package
        return None
    except Exception:
        return None


def download_pairs(codes):
    """下载并安装需要的语言包。en↔zh 这种要装两个方向。"""
    from argostranslate import package, translate

    have = installed()
    want = []
    base = codes[0]
    for other in codes[1:]:
        for a, b in ((base, other), (other, base)):
            if "%s→%s" % (a, b) not in have:
                want.append((a, b))

    if not want:
        say("  需要的语言包都已存在。")
        return True

    say("  要装 %d 个语言包：%s" % (
        len(want), "、".join("%s→%s" % p for p in want)))

    package.update_package_index()
    available = package.get_available_packages()

    ok_all = True
    for a, b in want:
        hit = None
        for p in available:
            if p.from_code == a and p.to_code == b:
                hit = p
                break
        if not hit:
            say("  ✗ 没有 %s→%s 的包，跳过。" % (a, b))
            ok_all = False
            continue
        say("  ↓ 下载 %s→%s …" % (a, b))
        try:
            path = hit.download()
            package.install_from_path(path)
            say("    ✓ 装好了")
        except Exception as e:
            say("    ✗ 失败：%s" % e)
            ok_all = False
    return ok_all


def main():
    ap = argparse.ArgumentParser(
        description="装离线翻译引擎（Argos Translate）")
    ap.add_argument("langs", nargs="*", default=[],
                    help="语言代码，比如 en zh ja。第一个当基准，其余和它互翻。")
    ap.add_argument("--engine-only", action="store_true",
                    help="只装引擎，不下载语言包")
    ap.add_argument("--list", action="store_true", help="看看现在装了什么")
    a = ap.parse_args()

    if a.list:
        say("引擎：%s" % ("已安装" if installed() or _has_engine() else "未安装"))
        got = installed()
        say("语言包：%s" % ("、".join(sorted(got)) if got else "（还没有）"))
        return 0

    if not check_python():
        return 1

    if not install_engine():
        return 1
    if a.engine_only:
        say()
        say("引擎装好了。要下语言包，再跑一次不带 --engine-only 的。")
        return 0

    codes = [c.lower() for c in (a.langs or ["en", "zh"])]
    bad = [c for c in codes if c not in LANGS]
    if bad:
        say("不认识的语言代码：%s" % "、".join(bad))
        say("支持：%s" % "、".join("%s(%s)" % (k, v) for k, v in LANGS.items()))
        return 1
    if len(codes) < 2:
        say("至少给两个语言，比如：en zh")
        return 1

    say()
    say("=== 2. 下载语言包 ===")
    ok = download_pairs(codes)

    say()
    got = installed()
    if got:
        say("当前已装：%s" % "、".join(sorted(got)))
    say()
    if ok:
        say("搞定。现在可以在「设置 → 翻译引擎」里选离线了。")
    else:
        say("有语言包没装成功，离线只能翻已装好的那几对。")
    return 0 if ok else 1


def _has_engine():
    try:
        import argostranslate.translate  # noqa: F401
        return True
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())
