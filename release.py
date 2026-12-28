# -*- coding: utf-8 -*-
"""一键发版：编译 + 打 tag + 传 GitHub Release。

    python release.py 1.0.1                  # 完整流程
    python release.py 1.0.1 --notes "修复xxx"  # 带自定义说明
    python release.py 1.0.1 --no-build        # 用现有 dist 里的 exe
    python release.py 1.0.1 --dry-run         # 只演练，不真发

为什么单独写一个脚本
--------------------
exe 走 Releases、不进 git 历史（见 .gitignore 里 dist/ 那段注释）。
于是发版变成"半手工"的多步操作，每一步都有踩过的坑：

1. **exe 正在运行就编译不出来**。PyInstaller 最后一步要把 exe 写进
   dist/，而 Windows 不允许覆盖正在执行的 exe 文件。build.py 会在
   文件被占用时报 PermissionError，位置埋在 PEP 517 那一层，看不出所以然。
   所以发版前必须先确认没有实例在跑。

2. **Release 资产名不能带中文**。实测：中文名上传后 GitHub 存成
   default.exe；再用 API 改名，中文被整个丢掉，只剩 "-v1.0.0.exe"。
   所以资产名统一 "LinTrans-v<版本>.exe"。

3. **传坏了没人知道**。所以传完下载回来算 MD5，和本地比对。

4. **tag 和代码不一致**。必须先 commit，再打 tag，否则 Release 指向的
   代码和 exe 对不上。
"""
import hashlib
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "划词翻译"
EXE = os.path.join(HERE, "dist", NAME + ".exe")
REPO = "JiHanson1/lintrans"


def sh(cmd, cwd=None, check=True, capture=True):
    """跑一条命令。失败时把 stdout+stderr 一起抛出来，方便定位。"""
    r = subprocess.run(cmd, cwd=cwd or HERE, shell=isinstance(cmd, str),
                       capture_output=capture, text=True, encoding="utf-8",
                       errors="replace")
    if check and r.returncode != 0:
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        raise RuntimeError("命令失败(%d): %s\n%s"
                           % (r.returncode, cmd, out[:2000]))
    return r


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def human(n):
    return "%.1f MB" % (n / (1024.0 * 1024.0))


def exe_running():
    """dist/划词翻译.exe 是否有实例正在运行。

    判据不是「进程名对得上」就够了 —— 用户可能开着的是别的目录里的旧 exe。
    但那种情况下 dist/ 里的文件是自由的，能正常覆盖，所以只看本文件是否被锁：
    尝试以写方式打开，被拒就是有人在跑。
    """
    if not os.path.exists(EXE):
        return False
    try:
        with open(EXE, "r+b"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def kill_running():
    """结束正在运行的实例。只在用户明确加 --kill 时调用。"""
    ps = ("Get-Process -Name '%s' -ErrorAction SilentlyContinue | "
          "Stop-Process -Force" % NAME)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   capture_output=True, text=True)


def git(args, check=True):
    return sh(["git"] + args, check=check).stdout.strip()


def ensure_clean_tree():
    """工作区必须干净。否则打出来的 tag 意味着什么连自己都说不清。"""
    dirty = git(["status", "--porcelain"])
    if dirty:
        raise RuntimeError(
            "工作区有未提交的改动，先提交再发版：\n" + dirty)


def all_tags():
    """本地 + 远程的全部版本 tag，返回 set。

    远程也要查。踩坑：v1.0.0 是上次用 `gh release create` 建的，
    它把 tag 推到了远程，但本地仓库没有 —— 只查 `git tag --list`
    会以为没发过版，于是放行同一个版本号，直到 push 才被远程拒绝。
    """
    tags = set()
    r = sh(["git", "tag", "--list", "v*"], check=False)
    for t in (r.stdout or "").splitlines():
        if t.strip():
            tags.add(t.strip())
    r2 = sh(["git", "ls-remote", "--tags", "origin", "v*"], check=False)
    for line in (r2.stdout or "").splitlines():
        if "refs/tags/" in line:
            t = line.split("refs/tags/", 1)[1].strip()
            if not t.endswith("^{}"):      # 跳过 peeled 行
                tags.add(t)
    return tags


def latest_tag():
    """最近的版本 tag，形如 v1.0.1。没有就返回 None。"""
    tags = all_tags()
    if not tags:
        return None
    # 按数值排，别按字符串（否则 v1.0.10 会排在 v1.0.9 前面）
    def key(t):
        m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", t)
        return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
    return sorted(tags, key=key)[-1]



def bump(ver):
    """v1.0.1 → v1.0.2（只动最后一位）。"""
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", ver or "")
    if not m:
        return "v1.0.1"
    a, b, c = m.groups()
    return "v%s.%s.%d" % (a, b, int(c) + 1)


def norm_ver(v):
    """统一成 "vX.Y.Z"。允许用户只写 1.0.1。"""
    v = (v or "").strip()
    if not v:
        return None
    if not re.match(r"^\d+\.\d+\.\d+$", v):
        raise RuntimeError("版本号要写成 1.0.1 这种三段式，收到：%s" % v)
    return "v" + v


def do_build():
    """调 build.py 编译。用同一个解释器，环境才一致。"""
    print("=== 编译 ===")
    r = subprocess.run([sys.executable, os.path.join(HERE, "build.py")],
                       cwd=HERE)
    if r.returncode != 0:
        raise RuntimeError("编译失败，退出码 %d" % r.returncode)
    if not os.path.exists(EXE):
        raise RuntimeError("编译声称成功，但没找到 %s" % EXE)


def stage_asset(ver):
    """把中文名的 exe 复制成纯英文资产名。

    GitHub 的 release asset 名不吃中文（详见文件头）。复制一份放在
    dist/ 下，不改原件、不产生 git 变更（dist/ 已被忽略）。
    """
    dst = os.path.join(HERE, "dist", "LinTrans-%s.exe" % ver)
    if os.path.exists(dst):
        try:
            os.remove(dst)
        except PermissionError:
            raise RuntimeError(
                "旧的 %s 正被占用，删不掉。关掉正在运行的实例再试"
                % os.path.basename(dst))
    import shutil
    try:
        shutil.copy2(EXE, dst)
    except PermissionError:
        raise RuntimeError(
            "复制 exe 失败：%s 被占用。\n"
            "  程序正在运行时会锁住自己的文件，即使只是复制也会被拒。\n"
            "  退出托盘里的划词翻译，或者加 --kill。" % os.path.basename(EXE))
    return dst


def create_release(ver, notes, asset, dry):
    """建 Release 并上传资产。

    用 --draft 先建，上传成功后再改成正式版 —— 这样中途断网不会留下一个
    点进去啥都没有的公开页面。
    """
    title = "划词翻译 %s" % ver
    if dry:
        print("  [dry-run] 会创建 Release %s 并上传 %s" % (ver, os.path.basename(asset)))
        return None

    r = sh(["gh", "release", "create", ver,
            "--repo", REPO,
            "--title", title,
            "--notes", notes,
            "--draft",
            asset], check=False)
    if r.returncode != 0:
        raise RuntimeError("创建 Release 失败：\n%s" % ((r.stdout or "") + (r.stderr or "")))

    # 草稿转正式
    r2 = sh(["gh", "release", "edit", ver, "--repo", REPO, "--draft=false"],
            check=False)
    if r2.returncode != 0:
        raise RuntimeError("转为正式发布失败（Release 仍是草稿）：\n%s"
                           % ((r2.stdout or "") + (r2.stderr or "")))
    return ver


def verify(ver, asset):
    """下载回来算 MD5，和本地比。传坏了当场就能发现，别等用户装上去。"""
    print("=== 校验 ===")
    local = md5(asset)
    print("  本地 MD5: %s" % local)
    import tempfile
    import urllib.request
    url = ("https://github.com/%s/releases/download/%s/%s"
           % (REPO, ver, os.path.basename(asset)))
    tmp = os.path.join(tempfile.gettempdir(), "lintrans_verify.exe")
    try:
        print("  下载中…")
        urllib.request.urlretrieve(url, tmp)
        remote = md5(tmp)
        print("  远程 MD5: %s" % remote)
        if local != remote:
            raise RuntimeError("MD5 不一致，上传的包可能损坏！")
        print("  ✓ 一致")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def main(argv):
    args = list(argv[1:])
    dry = "--dry-run" in args
    no_build = "--no-build" in args
    kill = "--kill" in args
    notes = ""
    ver = None

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--notes":
            i += 1
            notes = args[i] if i < len(args) else ""
        elif a in ("--dry-run", "--no-build", "--kill"):
            pass
        elif a.startswith("-"):
            raise RuntimeError("不认识的参数：%s" % a)
        else:
            ver = a
        i += 1

    os.chdir(HERE)

    # 版本号：没给就自动 patch +1
    ver = norm_ver(ver) or bump(latest_tag())
    # 重复检查要连远程一起看 —— 上次 gh release create 建的 v1.0.0
    # 本地根本没这个 tag，只查本地会放行，然后 push 时被远程拒绝。
    if ver in all_tags():
        raise RuntimeError("tag %s 已存在（本地或远程），换个版本号" % ver)
    print("=== 目标版本 %s ===" % ver)

    # exe 占着就编译不了，提前说清楚，别让用户对着 PyInstaller 的报错猜。
    # PyInstaller 要往 dist/ 写同名文件，Windows 不允许覆盖正在执行的 exe；
    # build.py 那套 rename 兜底同样会失败（改名也是写）。
    # dry-run / --no-build 不碰文件，不需要这条限制。
    if (not dry) and (not no_build) and exe_running():
        if kill:
            print("  dist 里的 exe 正在运行，先结束它")
            kill_running()
            import time
            time.sleep(1.5)
            if exe_running():
                raise RuntimeError("结束了进程，但 exe 仍然被占用，稍等几秒再试")
        else:
            raise RuntimeError(
                "dist/%s.exe 正在运行，无法覆盖。\n"
                "  退出托盘里的划词翻译，或者加 --kill 让我来关。\n"
                "  （--kill 会强杀进程，未保存的翻译内容会丢）" % NAME)

    # 工作区要干净：tag 指向的代码必须和 exe 对得上。
    # dry-run 只演练不改东西，允许脏工作区，否则改脚本时没法预览。
    if not dry:
        ensure_clean_tree()

    if not no_build:
        if dry:
            print("  [dry-run] 跳过编译")
        else:
            do_build()

    if not os.path.exists(EXE):
        raise RuntimeError("找不到 exe：%s（先跑 build.py，或去掉 --no-build）" % EXE)

    size = os.path.getsize(EXE)
    print("  产物 %s (%s)" % (os.path.basename(EXE), human(size)))

    if dry:
        # 演练不真复制：stage_asset 会往 dist/ 写文件，那是实际改动
        asset = os.path.join(HERE, "dist", "LinTrans-%s.exe" % ver)
        print("  资产名 %s（纯英文，规避中文名被 GitHub 吞掉）"
              % os.path.basename(asset))
    else:
        asset = stage_asset(ver)
        print("  资产名 %s（纯英文，规避中文名被 GitHub 吞掉）"
              % os.path.basename(asset))

    if not notes:
        notes = "划词翻译 %s" % ver

    if dry:
        print("\n=== dry-run 结束，未做任何改动 ===")
        print("  将执行：git tag %s && git push --tags" % ver)
        print("  将上传：%s" % os.path.basename(asset))
        return 0

    # 打 tag 并推代码 —— Release 指向的代码必须和 exe 一致
    print("=== 打 tag 并推送 ===")
    sh(["git", "tag", "-a", ver, "-m", "划词翻译 %s" % ver])
    sh(["git", "push", "--follow-tags"])
    # --follow-tags 只在推 commit 时顺带推 annotated tag，如果当前分支
    # 已经是最新（没有新提交），tag 根本不会被带上。显式再推一次。
    sh(["git", "push", "origin", ver], check=False)
    print("  ✓ %s" % ver)

    print("=== 创建 Release ===")
    create_release(ver, notes, asset, dry)

    verify(ver, asset)

    print()
    print("=== 发布完成 ===")
    print("  https://github.com/%s/releases/tag/%s" % (REPO, ver))
    print("  资产 %s (%s)" % (os.path.basename(asset), human(size)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except RuntimeError as e:
        print()
        print("!! %s" % e)
        sys.exit(1)
