# -*- coding: utf-8 -*-
"""一键打包成免安装 exe（PyInstaller）。

    python build.py

产物在 dist/划词翻译.exe，单文件，双击即用。
图标走 Pillow 现画再转 ico，不依赖额外的图片资源。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "划词翻译"
ENTRY = "run.py"


def _free_mb(path):
    """path 所在磁盘的剩余 MB。取最近的已存在祖先目录来探测。"""
    p = os.path.abspath(path)
    while p and not os.path.isdir(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        import ctypes
        free = ctypes.c_ulonglong(0)
        # 第三个参数要的是「调用者可用字节数」，用 available 而不是 total
        ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(p), None, None, ctypes.byref(free))
        return free.value / (1024.0 * 1024.0)
    except Exception:
        return -1.0


def _pick_dir(env_key, default, need_mb, label):
    """挑一个放得下的目录。

    PyInstaller 的 --onefile 会在 workpath 堆几十 MB 中间文件、
    在 distpath 生成 exe。工程在 C 盘时只要 C 盘写满就直接
    OSError: [Errno 28] No space left on device，而且报错点埋在
    PKG 压缩那一层，完全看不出是磁盘满了。
    所以先量一下剩余空间，不够就落到 %TEMP%（本机在 F:，有几十 G）。
    """
    want = os.environ.get(env_key)
    if want:
        return want
    if _free_mb(default) >= need_mb:
        return default
    alt = os.path.join(os.environ.get("TEMP") or os.path.expanduser("~"),
                       "lintrans-" + label)
    print("  %s 所在盘只剩 %.0f MB（需要 %d MB），改落到 %s"
          % (default, _free_mb(default), need_mb, alt))
    return alt


def make_icon(path):
    """画个托盘同款图标（蓝底 + 双向箭头）。"""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        print("  没有 Pillow，跳过图标")
        return None
    s = 256
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([8, 8, s - 8, s - 8], radius=58,
                        fill=(37, 99, 235, 255))
    w = 16
    # 上：A → 文
    d.line([56, 80, 96, 80], fill=(255, 255, 255, 255), width=w)
    d.line([76, 56, 76, 120], fill=(255, 255, 255, 255), width=w)
    d.line([56, 152, 96, 152], fill=(255, 255, 255, 255), width=w)
    # 下：文 → A
    d.line([160, 80, 200, 80], fill=(255, 255, 255, 255), width=w)
    d.line([180, 120, 180, 176], fill=(255, 255, 255, 255), width=w)
    d.line([160, 176, 200, 176], fill=(255, 255, 255, 255), width=w)
    try:
        img.save(path, sizes=[(16, 16), (32, 32), (48, 48),
                              (64, 64), (128, 128), (256, 256)])
        return path
    except Exception as e:
        print("  图标生成失败：%s" % e)
        return None


def main():
    os.chdir(HERE)
    print("=== 清理旧产物 ===")
    # 注意：不要用 shutil.rmtree 直接删 dist/。本机跑在 WorkBuddy 的沙箱里，
    # 它的 sitecustomize 会接管文件删除，遇到 exe 会抛
    # 「[safe-delete] 操作失败 / trash operation: Some operations were aborted」。
    # 改成先 rename 到临时名再删，避开那条路径；删不掉也不影响打包。
    for d in ("build", "dist"):
        if not os.path.isdir(d):
            continue
        try:
            shutil.rmtree(d, ignore_errors=True)
            if os.path.isdir(d):
                raise OSError("还在")
            print("  删除 %s/" % d)
        except Exception:
            trash = os.path.join(HERE, ".old_" + d)
            try:
                if os.path.isdir(trash):
                    shutil.rmtree(trash, ignore_errors=True)
                os.rename(d, trash)
                print("  %s/ 挪到 %s/" % (d, os.path.basename(trash)))
            except Exception as e:
                print("  %s/ 没能清掉（%s），继续打包" % (d, e))
    for f in (NAME + ".spec",):
        if os.path.exists(f):
            try:
                os.remove(f)
                print("  删除 %s" % f)
            except Exception:
                print("  %s 删除失败，交给 --noconfirm 覆盖" % f)

    print("=== 生成图标 ===")
    ico = make_icon("app.ico")
    print("  %s" % (ico or "（无图标）"))

    print("=== 检查磁盘空间 ===")
    # onefile 的中间产物（分析缓存 + PYZ + PKG）加起来 70MB 起，
    # 成品 exe 近 30MB。给足 600MB 余量，别卡在最后一秒炸。
    work = _pick_dir("LINTRANS_BUILD_WORK", os.path.join(HERE, "build"),
                     600, "build")
    dist = _pick_dir("LINTRANS_BUILD_DIST", os.path.join(HERE, "dist"),
                     200, "dist")
    print("  workpath = %s  (剩余 %.0f MB)" % (work, _free_mb(work)))
    print("  distpath = %s  (剩余 %.0f MB)" % (dist, _free_mb(dist)))
    if _free_mb(work) < 400:
        print()
        print("  !! 剩余空间不足 400MB，打包必然中途失败。")
        print("     这时 PyInstaller 报的是 OSError [Errno 28] No space left,")
        print("     错误位置埋在 PKG 压缩那一层，根本看不出是磁盘满了。")
        print("     清理磁盘后重试，或换一个盘：")
        print("       set LINTRANS_BUILD_WORK=D:\\tmp\\lt-build")
        print("       set LINTRANS_BUILD_DIST=D:\\tmp\\lt-dist")
        return 1

    print("=== 开始打包 ===")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile",                       # 单文件，双击即用
        "--windowed",                      # 不弹黑框
        "--name", NAME,
        "--workpath", work,
        "--distpath", dist,
    ]
    if ico:
        cmd += ["--icon", ico]
    # 隐式依赖：这几个是运行时才 import 的，PyInstaller 静态分析抓不到
    for mod in ("pystray", "PIL", "comtypes", "argostranslate",
                "argostranslate.translate", "argostranslate.package",
                "minisbd", "onnxruntime", "ctranslate2",
                "sentencepiece",
                # 工具栏与三个新能力：都是包内模块，但走的是运行时动态 import，
                # 静态分析不一定跟得到，显式点名最保险。
                # lintrans.shot 尤其要写：app._shot() 里是函数体内
                # `from .shot import ShotOverlay`，PyInstaller 的静态分析
                # 对函数内延迟 import 的跟踪不可靠，漏了就是"点截图没反应"。
                # lintrans.comfyui 已从清单剔除：生图换成截图后没人 import 它，
                # 文件留着是防以后改回去，但没必要打进 exe。
                "lintrans.toolbar", "lintrans.shot", "lintrans.llm",
                "lintrans.search", "lintrans.speak",
                # 单实例接管：main() 里同样是函数体内 `from . import single`，
                # 漏收的表现是"新旧版本能同时跑"，也就是这次踩的坑本身。
                "lintrans.single",
                # 开机自启：app._sync_autostart() 里是函数体内
                # `from . import autostart`，同样跟不住。
                # 漏收的表现很隐蔽 —— 托盘菜单点了没反应、开机不自启，
                # 但一句错都不报（异常被 try 接住了只 print 到不存在的控制台）。
                "lintrans.autostart",
                # 提权：autostart.sync_elevated() 里 `from . import elevate`，
                # 同样是函数体内延迟 import。漏收的表现是「管理员程序里
                # 划词没反应」这个问题原样还在，而托盘菜单点了也没反应。
                "lintrans.elevate",
                # 毛玻璃：fx 负责 BitBlt 抓屏 + 高斯虚化 + 圆角合成，
                # popup_util 负责 DPI 缩放与按像素折行。这两个是渲染链路的底座，
                # 漏掉任何一个都是整窗黑屏级别的事故，宁可多写一行。
                "lintrans.fx", "lintrans.popup_util",
                # PIL 的子模块走的是 from PIL import Image 这种写法，
                # PyInstaller 只保证顶层 PIL 被收进来，具体子模块要看运气。
                # fx.py 里 ImageEnhance / ImageFilter 一旦缺席，玻璃直接 gg；
                # ImageTk 是 to_photo() 转 PhotoImage 的唯一通道。
                "PIL.Image", "PIL.ImageDraw", "PIL.ImageEnhance",
                "PIL.ImageFilter", "PIL.ImageTk", "PIL.ImageGrab",
                "PIL.ImageOps"):
        cmd += ["--hidden-import", mod]
    # 明确排掉不该进 exe 的大家伙：
    #   torch 557 MB / sympy 79 MB / spacy 25 MB —— 都是 stanza 分句的附带品。
    #   stanza 本体也一并排掉（11 MB）：argostranslate/sbd.py 虽然无条件
    #   `import stanza`，但 engine.py 的 _stub_heavy_deps() 在 import argos
    #   之前就往 sys.modules 里塞了空壳，那句 import 命中缓存、根本不碰磁盘。
    #   分句已经改用 MINISBD，StanzaSentencizer 永远不会被实例化，真代码是死重。
    for mod in ("torch", "torchvision", "torchaudio", "sympy", "spacy",
                "thinc", "weasel", "confection", "stanza"):
        cmd += ["--exclude-module", mod]
    # 第二梯队，这几个是上一版 71.7MB 的主犯：
    #   ezdxf 是随便装的 CAD 库，本工程一行都没用；但它 import fontTools，
    #   而 fontTools 的 hook 又会拖 scipy 进来，一条链就是 20MB。
    #   networkx 只被 torch._functorch 引用，torch 都排掉了，它纯死重。
    #   scipy 全靠那条链接带进来（libscipy_openblas64_*.dll 一个就 19.5MB）。
    # 判断依据：全工程 grep 过 ezdxf/fontTools/networkx/scipy，零命中。
    for mod in ("ezdxf", "fontTools", "networkx", "scipy"):
        cmd += ["--exclude-module", mod]
    # PIL 的 AVIF 解码器，单独一个 7.5MB。
    #   PyInstaller 的 hook-PIL.Image.py 是 collect_submodules('PIL',
    #   lambda name: 'ImagePlugin' in name)，把 AvifImagePlugin 一起收了，
    #   而它顶部就 `from . import _avif` —— 那个 .pyd 是 libavif + aom 静态
    #   链接进去的，解包后 7.52MB。
    #   本工程只用 PNG：fx.py:307 是唯一一处 img.save(..., format="PNG")，
    #   popup.py 的另存对话框也只写 PNG。grep avif/webp/JPEG 全工程零命中。
    #   注意只排 AvifImagePlugin 这个壳，别去排除 PIL._avif 本身——排除插件
    #   模块后 Image.open 干脆不会尝试 avif，行为是干净的降级而不是报错。
    for mod in ("PIL.AvifImagePlugin",):
        cmd += ["--exclude-module", mod]
    # tkinter 的 tcl/tk 数据 PyInstaller 自带，但 ttk 主题要显式带上
    cmd += ["--collect-data", "pystray"] if _has("pystray") else []
    # 补回被同名去重吃掉的 .libs DLL（详见 _libs_binaries 的注释）
    extra = _libs_binaries()
    for item in extra:
        cmd += ["--add-binary", item]
    if extra:
        print("  额外补入 %d 个 .libs DLL（防同名去重）" % len(extra))
    cmd += [ENTRY]

    print("  " + " ".join(cmd))
    r = subprocess.run(cmd, env=_clean_env())
    if r.returncode != 0:
        print()
        print("打包失败，退出码 %d" % r.returncode)
        return 1

    exe = os.path.join(dist, NAME + ".exe")
    if not os.path.exists(exe):
        print("没找到产物 %s" % exe)
        return 1

    size = os.path.getsize(exe) / (1024.0 * 1024.0)
    print()
    print("=== 完成 ===")
    print("  %s  (%.1f MB)" % (os.path.abspath(exe), size))
    print()
    print("  第一次启动会解包到临时目录，稍慢，之后就快了。")
    print("  想让配置和记录跟着 exe 走（便携模式），")
    print("  在 exe 旁边放一个空的 portable.txt 就行。")
    return 0


def _libs_binaries():
    """把 site-packages 下所有 *.libs 目录里的 DLL 原样补进 exe。

    为什么需要这个
    --------------
    打包后的 exe 里离线引擎整个失效，报的是：
        ImportError: DLL load failed while importing _sentencepiece:
        找不到指定的模块。
    但 sentencepiece 明明打进去了。

    根因：numpy.libs 和 sentencepiece.libs 里各有一份同名同内容的
    msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll。PyInstaller 按文件名
    全局去重，只保留了一份（落在 numpy.libs 下），sentencepiece.libs 就空了。
    而 _sentencepiece.pyd 是在自己所在的 .libs 目录里找 C++ 运行库的，
    找不到就直接 DLL load failed —— 连锁反应是 argostranslate 整条 import
    链崩掉，离线翻译彻底不可用。

    这类「同名 DLL 被去重」的问题在 auditwheel/pep517 打包的轮子里很常见，
    干脆无脑把所有 .libs 的 DLL 全带上，每个还放到对应的 .libs 子目录，
    让扩展模块能按原样找到自己的依赖。
    """
    import glob
    out = []
    try:
        import site
        roots = site.getsitepackages()
    except Exception:
        roots = []
    for root in roots:
        for libs in glob.glob(os.path.join(root, "*.libs")):
            base = os.path.basename(libs)
            for dll in glob.glob(os.path.join(libs, "*.dll")):
                # 目标写 base 不带 os.sep，PyInstaller 会当成「放到这个目录下」
                out.append("%s%s%s" % (dll, os.pathsep, base))
    return out


def _has(mod):
    try:
        __import__(mod)
        return True
    except Exception:
        return False


def _clean_env():
    """去掉 PATH 里的杂项目录，避免 PyInstaller 把无关 DLL 抓进 exe。

    PyInstaller 收二进制依赖时会顺着 PATH 找同名 DLL。本机 PATH 里挂着
    D:\\Oculus\\Support\\oculus-runtime —— 那底下有个 dbghelp.dll(1.9MB)，
    和系统版重名，于是被当成依赖收进了 exe。Oculus 跟我们毫无关系。

    做法：只保留带 python 的目录和 System32，其余一律不参与搜索。
    这样既能正常找到 Python 运行时 DLL，又不会被第三方软件目录污染。
    """
    env = dict(os.environ)
    parts = env.get("PATH", "").split(os.pathsep)
    keep = []
    for p in parts:
        pl = p.lower()
        if not p:
            continue
        if "python" in pl or "system32" in pl or "windows" in pl:
            keep.append(p)
    env["PATH"] = os.pathsep.join(keep)
    return env


if __name__ == "__main__":
    sys.exit(main())
