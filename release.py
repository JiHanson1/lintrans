# -*- coding: utf-8 -*-
"""一键发版：编译 + 打 tag + 传 GitHub Release。

    python release.py 1.0.1                  # 完整流程（源码变过就编译）
    python release.py 1.0.1 --notes "修复xxx"  # 带自定义说明
    python release.py 1.0.1 --build          # 强制重新编译
    python release.py 1.0.1 --no-build       # 强制不编译，用 dist 里的 exe
    python release.py 1.0.1 --dry-run        # 只演练，不真发
    python release.py 1.0.1 --kill           # exe 在跑，先结束它

不写版本号就自动 patch +1。要不要编译由源码指纹决定：指纹存在
dist/.build-stamp.json，编译成功才写，所以中途失败一定重编译。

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

5. **白编译 96 秒，或者更糟：发了个旧包**。所以按源码指纹判断要不要编。
   判据不是 mtime（杀软扫一下、复制一次就乱），也不是 git commit hash
   （工作区有未提交改动时它毫无变化，会静默发出旧 exe）。见 fingerprint()。
"""
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "划词翻译"
EXE = os.path.join(HERE, "dist", NAME + ".exe")
REPO = "JiHanson1/lintrans"

# 上次编译留下的记录。放 dist/ 下有两个好处：已被 .gitignore 忽略
# （不会弄脏 git status），而且和 exe 同生共死 —— build.py 每次都会
# 清空 dist/，这份记录自然跟着失效，不存在「记录比 exe 新」的错配。
STAMP = os.path.join(HERE, "dist", ".build-stamp.json")

# 真正会进 exe 的东西。README、.gitignore、release.py 改了不影响产物，
# 不该触发重编译；反过来 app.ico 和 build.py（打包参数都在里面）必须算。
SOURCE_GLOBS = ("run.py", "build.py", "app.ico", "lintrans/*.py")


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


def source_files():
    """会进 exe 的源文件清单，按路径排序保证顺序稳定。"""
    out = []
    for pat in SOURCE_GLOBS:
        for p in glob.glob(os.path.join(HERE, pat)):
            if os.path.isfile(p):
                out.append(p)
    # 去重（run.py 这种单个文件不会被两个 pattern 命中，但保险）
    return sorted(set(out))


def fingerprint():
    """给所有源文件算一个指纹：路径 + 内容 + 大小一起哈希。

    为什么不直接看 exe 的 mtime
    ---------------------------
    因为 exe 可能被别的东西碰过（复制、杀软扫描、"最后访问时间"更新），
    mtime 一变就误判成"源码改过了"，白编译 96 秒。反过来说，如果源码
    改了又改回去，mtime 更是完全没法反映真实状态。

    为什么不用 git 的 commit hash
    ----------------------------
    工作区有未提交改动时（先编译看效果、再决定要不要提交，这是常态），
    commit hash 一点变化都没有，于是"改了三处却没重编译，直接发了个旧包"
    —— 这是最危险的一种错，发出去的 exe 和 tag 指的代码对不上。

    所以按文件内容算。路径也进哈希：改文件名为 abc.py 也是要重编译的。

    为什么要归一化换行符
    -------------------
    本机 `core.autocrlf=true`（Git for Windows 默认），仓库里存 LF，
    检出到工作区是 CRLF。于是 `git checkout` / `git stash pop` / 切分支
    之后，文件字节从 LF 全变成 CRLF —— git 认为干净（换行符差异被忽略），
    但字节级哈希会变，于是白编译一次。

    而换行符对产物毫无影响：CPython 编译时把 \\r\\n 当 \\n 处理，
    co_code 与行号都一致。所以文本文件先归一化成 LF 再哈希；
    二进制（app.ico）保持原样。

    注意 PyInstaller 的产物本身不可复现（--onefile 里带时间戳），
    所以不能用 exe 的哈希做比较，只能用源码指纹。
    """
    h = hashlib.sha256()
    files = source_files()
    for path in files:
        rel = os.path.relpath(path, HERE).replace("\\", "/")
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        with open(path, "rb") as f:
            data = f.read()
        if rel.endswith(".py"):
            # 只归一化 CRLF，不碰裸 CR（老式 Mac 换行），也不碰二进制
            data = data.replace(b"\r\n", b"\n")
        h.update(data)
        h.update(b"\0")
    return h.hexdigest(), files


def read_stamp():
    """读上次编译的指纹记录。文件坏了就当没有，不抛异常。"""
    try:
        with open(STAMP, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("fingerprint"):
            return data
    except (OSError, ValueError):
        pass
    return None


def write_stamp(fp, exe_hash, files):
    """记下这次编译的指纹，下次靠它判断要不要重编译。"""
    try:
        with open(STAMP, "w", encoding="utf-8") as f:
            json.dump({"fingerprint": fp,
                       "exe_md5": exe_hash,
                       "files": len(files),
                       "built_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                      f, ensure_ascii=False, indent=2)
    except OSError as e:
        # 记不下来不影响发版，只是下次会多编译一次
        print("  !! 写编译记录失败（%s），下次会重新编译" % e)


def changed_since_build():
    """返回 (是否需要在编译, 原因)。原因用来给人看，别让人对着结论猜。"""
    if not os.path.exists(EXE):
        return True, "dist/ 里没有 exe"
    stamp = read_stamp()
    if not stamp:
        # 区分"从来没有"和"有但坏了"：后者说明有人动过 dist/，
        # 值得说清楚，别让人以为是第一次跑
        if os.path.exists(STAMP):
            return True, "编译记录损坏或格式不对，无法确认 exe 是否最新"
        return True, "没有编译记录（第一次用这个脚本发版）"

    fp, _ = fingerprint()
    if fp != stamp.get("fingerprint"):
        return True, "源码在上次编译后有改动"

    # 源码没变，但 exe 被换掉了（比如手动复制了别的版本进来）
    if stamp.get("exe_md5") and md5(EXE) != stamp["exe_md5"]:
        return True, "exe 文件被替换过，与编译记录不符"

    return False, "源码与上次编译时一致"


def do_build():
    """调 build.py 编译。用同一个解释器，环境才一致。"""
    print("=== 编译 ===")
    fp, files = fingerprint()
    print("  源码 %d 个文件，指纹 %s…" % (len(files), fp[:16]))
    r = subprocess.run([sys.executable, os.path.join(HERE, "build.py")],
                       cwd=HERE)
    if r.returncode != 0:
        raise RuntimeError("编译失败，退出码 %d" % r.returncode)
    if not os.path.exists(EXE):
        raise RuntimeError("编译声称成功，但没找到 %s" % EXE)
    # 编译成功才写记录。中途失败不写，下次照样重编译。
    write_stamp(fp, md5(EXE), files)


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
    force_build = "--build" in args
    kill = "--kill" in args
    notes = ""
    ver = None

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--notes":
            i += 1
            notes = args[i] if i < len(args) else ""
        elif a in ("--dry-run", "--no-build", "--build", "--kill"):
            pass
        elif a.startswith("-"):
            raise RuntimeError("不认识的参数：%s" % a)
        else:
            ver = a
        i += 1

    if no_build and force_build:
        raise RuntimeError("--no-build 和 --build 是相反的，只能选一个")

    os.chdir(HERE)

    # 版本号：没给就自动 patch +1
    ver = norm_ver(ver) or bump(latest_tag())
    # 重复检查要连远程一起看 —— 上次 gh release create 建的 v1.0.0
    # 本地根本没这个 tag，只查本地会放行，然后 push 时被远程拒绝。
    if ver in all_tags():
        raise RuntimeError("tag %s 已存在（本地或远程），换个版本号" % ver)
    print("=== 目标版本 %s ===" % ver)

    # 要不要编译：默认看源码指纹，--build 强制编、--no-build 强制不编。
    if no_build:
        need, why = False, "加了 --no-build"
    elif force_build:
        need, why = True, "加了 --build"
    else:
        need, why = changed_since_build()
    print("=== 编译判断 === %s（%s）" % ("要编译" if need else "跳过编译", why))

    # exe 占着就编译不了，提前说清楚，别让用户对着 PyInstaller 的报错猜。
    # PyInstaller 要往 dist/ 写同名文件，Windows 不允许覆盖正在执行的 exe；
    # build.py 那套 rename 兜底同样会失败（改名也是写）。
    # 不编译就不碰 dist/ 里的 exe，不需要这条限制。
    if need and (not dry) and exe_running():
        if kill:
            print("  dist 里的 exe 正在运行，先结束它")
            kill_running()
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

    if need:
        if dry:
            print("  [dry-run] 跳过编译")
        else:
            do_build()
    else:
        print("  复用 %s（%s）" % (os.path.basename(EXE), why))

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
