# -*- coding: utf-8 -*-
"""翻译引擎。在线走 Google 免费端点（失败回落 MyMemory），离线走 Argos Translate。

离线引擎是可选依赖，没装时给出明确的安装指引，不静默失败。
"""
import json
import os
import re
import sys
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request

from . import languages as L

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"
TIMEOUT = 8


class TranslateError(Exception):
    pass


class Result:
    """翻译结果。pos 是词性拆解，phonetic 是音标。"""

    def __init__(self, text="", src="", dst="", engine="", phonetic="",
                 pos=None, elapsed=0.0, flipped=False):
        self.text = text
        self.src = src
        self.dst = dst
        self.engine = engine
        self.phonetic = phonetic
        self.pos = pos or []
        self.elapsed = elapsed
        # 用户目标语言和原文语言撞了，引擎自动换了另一个目标语言。
        # UI 靠它显示一行说明，免得用户以为翻译错了。
        self.flipped = flipped

    def as_dict(self):
        return {
            "text": self.text, "src": self.src, "dst": self.dst,
            "engine": self.engine, "phonetic": self.phonetic,
            "pos": self.pos, "elapsed": round(self.elapsed, 2),
            "flipped": self.flipped,
        }



# ---------------------------------------------------------------- 在线引擎

def _http_json(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _google(text, src, dst):
    """Google 免费端点。dt=bd 拿到词性/词典，dt=rm 拿到音标。"""
    q = urllib.parse.quote(text)
    url = ("https://translate.googleapis.com/translate_a/single"
           "?client=gtx&dt=t&dt=bd&dt=rm&dj=1&sl=%s&tl=%s&q=%s" % (src, dst, q))
    data = _http_json(url)

    parts = []
    for seg in data.get("sentences") or []:
        t = seg.get("trans")
        if t:
            parts.append(t)
    out = "".join(parts).strip()
    if not out:
        raise TranslateError("在线引擎未返回译文")

    detected = data.get("src") or (src if src != "auto" else "")

    phonetic = ""
    for seg in data.get("sentences") or []:
        if seg.get("src_translit"):
            phonetic = seg["src_translit"].strip()
            break

    pos = []
    d = data.get("dict")
    if isinstance(d, list):
        for entry in d:
            raw = entry.get("terms") or []
            if not raw:
                continue
            # terms 和 entry 一一对应，entry 里带 score。
            # 长尾烂词条（比如 resilient 会给个「仡」，score 1.7e-05）
            # 就是靠这个过滤掉的——正常译法都在 1e-3 以上。
            scores = [e.get("score") or 0.0 for e in (entry.get("entry") or [])]
            keep = []
            for i, t in enumerate(raw):
                if not t:
                    continue
                sc = scores[i] if i < len(scores) else 0.0
                if sc < 1e-4:          # 置信度过低，宁可不显示
                    continue
                if t not in keep:
                    keep.append(t)
                if len(keep) >= 6:
                    break
            if keep:
                pos.append({"pos": entry.get("pos", ""), "terms": keep})
    return Result(out, detected, dst, "在线", phonetic, pos)


def _mymemory(text, src, dst):
    """备用：MyMemory。免费额度有限，只在主引擎失败时兜底。"""
    sl = "zh-CN" if src == "auto" else src
    if src == "auto":
        sl = L.detect_by_script(text)
    url = "https://api.mymemory.translated.net/get?q=%s&langpair=%s" % (
        urllib.parse.quote(text), urllib.parse.quote("%s|%s" % (sl, dst)))
    data = _http_json(url)
    out = (data.get("responseData") or {}).get("translatedText") or ""
    out = out.strip()
    if not out or out.startswith("MYMEMORY WARNING"):
        raise TranslateError("备用引擎无译文")
    return Result(out, sl, dst, "在线·备", "", [])


# ---------------------------------------------------------------- 离线引擎

_offline_lock = threading.Lock()
_offline_cache = {}
_offline_ok = None


def _prep_argos_env():
    """在 import argostranslate 之前把分句器切成 MINISBD。

    argostranslate 默认用 stanza 分句，而 stanza 硬依赖 torch——
    光 torch 一个就 557 MB，打包进去 exe 会从 30 MB 涨到 300 MB+，
    为了一个「哪里断句」的功能付这个代价不值。
    MINISBD 走 onnxruntime（54 MB），实测分句结果一致：
        「今天天气不错，我们去公园吧。」→ "It's a nice day. Let's go to the park."
    这个环境变量必须在第一次 import 之前设好，settings.py 是导入时读一次的，
    之后再改就不生效了。
    """
    os.environ.setdefault("ARGOS_CHUNK_TYPE", "MINISBD")
    # settings.py:164 拿这个开关决定要不要把 stanza 当成可用后端；
    # package.py:287 装包时也会看它。置 0 之后 argostranslate 压根不去 import
    # stanza，torch 也就不会被拖进来（实测能省 557 MB）。
    os.environ.setdefault("ARGOS_STANZA_AVAILABLE", "0")
    # 顺手把设备钉在 CPU：本机是 N 卡，但翻译这点计算量用 cuda 反而慢，
    # 还要在启动时初始化 CUDA 上下文。
    os.environ.setdefault("ARGOS_DEVICE_TYPE", "cpu")
    _stub_heavy_deps()


def _stub_heavy_deps():
    """把 stanza / spacy 换成空壳，挡住 argostranslate 的顶层 import。

    sbd.py 第 12 行是无条件 `import stanza`，而 stanza 一进来就拖着 torch。
    我们既然已经钉死用 MINISBD 分句，StanzaSentencizer 这个类根本不会被实例化，
    那个 import 纯属白付代价。塞个空模块进 sys.modules，import 就秒过，
    torch 不进内存、PyInstaller 打包时也不会顺着依赖树把它扫进来。

    注意必须「先占坑」而不是事后 del——Python 的 import 会直接命中
    sys.modules 里的缓存对象，根本不去磁盘找。
    """
    for name in ("stanza", "spacy"):
        if name in sys.modules:
            continue
        mod = types.ModuleType(name)
        mod.__file__ = "<stubbed:%s>" % name      # inspect 要摸这个属性
        mod.__version__ = "0.0.0-stub"
        if name == "stanza":
            def _no_stanza(*a, **k):
                raise RuntimeError(
                    "stanza 已被停用（本程序改用 MINISBD 分句）。"
                    "如果你确实需要 stanza，删掉 engine.py 里的 _stub_heavy_deps 调用。")
            mod.Pipeline = _no_stanza
        sys.modules[name] = mod


def offline_available():
    global _offline_ok
    if _offline_ok is None:
        try:
            _prep_argos_env()
            import argostranslate.translate  # noqa: F401
            _offline_ok = True
        except Exception:
            _offline_ok = False
    return _offline_ok


def installed_pairs():
    """已装好的离线语言对，形如 ['en→zh', 'ja→zh']。"""
    if not offline_available():
        return []
    try:
        _prep_argos_env()
        from argostranslate import translate
        # translations_to 里装的是 CachedTranslation，直接读 to_lang.code。
        # 老代码写的是 t.to_code —— 那个属性根本不存在，一调就抛异常，
        # 被下面的 except 吞掉，结果永远是空列表，设置页永远显示「没装语言包」。
        pairs = set()
        for f in translate.get_installed_languages():
            for t in f.translations_to:
                a, b = t.from_lang.code, t.to_lang.code
                # argos 会给每个语言塞一个指向自己的直通翻译（en→en / zh→zh），
                # 那不是真的语言包，显示出来只会让人以为装了 4 个。
                if a != b:
                    pairs.add("%s→%s" % (a, b))
        return sorted(pairs)
    except Exception:
        return []


def install_package(from_code, to_code, on_stage=None):
    """下载并安装一个语言包。返回 (ok, 说明)。

    设置页里点「下载语言包」走的就是这儿。单个包 70~150 MB，
    给 on_stage 喂进度文案，界面上那一行才会动。
    """
    def say(t):
        if on_stage:
            try:
                on_stage(t)
            except Exception:
                pass

    if not offline_available():
        return False, "离线引擎未安装"
    try:
        _prep_argos_env()
        import argostranslate.package as P
        say("正在取语言包列表…")
        P.update_package_index()
        target = None
        for p in P.get_available_packages():
            if p.from_code == from_code and p.to_code == to_code:
                target = p
                break
        if target is None:
            return False, "官方索引里没有 %s→%s 这个包" % (from_code, to_code)

        say("正在下载 %s→%s（几十到一百多 MB，慢慢来）…" % (from_code, to_code))
        path = target.download()
        say("下载完成，正在安装…")
        P.install_from_path(path)
        # 装完要让 translate 那边的语言列表重新读一次
        global _offline_cache
        with _offline_lock:
            _offline_cache = {}
        say("装好了")
        return True, "已安装 %s→%s" % (from_code, to_code)
    except Exception as e:
        return False, "安装失败：%s" % e


def _offline(text, src, dst):
    if not offline_available():
        raise TranslateError("离线引擎未安装")
    sl = L.offline_code(src if src != "auto" else L.detect_by_script(text))
    dl = L.offline_code(dst)
    if sl == dl:
        raise TranslateError("源语言与目标语言相同")
    try:
        _prep_argos_env()
        from argostranslate import translate
    except Exception as e:
        raise TranslateError("离线引擎加载失败：%s" % e)

    key = (sl, dl)
    with _offline_lock:
        tr = _offline_cache.get(key)
        if tr is None:
            langs = {lang.code: lang for lang in translate.get_installed_languages()}
            if sl not in langs or dl not in langs:
                raise TranslateError("缺少离线语言包：%s → %s" % (sl, dl))
            tr = langs[sl].get_translation(langs[dl])
            if tr is None:
                raise TranslateError("缺少离线语言包：%s → %s" % (sl, dl))
            _offline_cache[key] = tr
    return Result(tr.translate(text), sl, dst, "离线", "", [])


# ---------------------------------------------------------------- 统一入口

_CACHE = {}
_CACHE_MAX = 400


def _base(code):
    """zh-CN / zh-TW → zh。"""
    return (code or "").split("-")[0].lower()


def _alt_target(dst):
    """撞车时换的目标：中文换英语，其它一律换中文。

    用户是中文环境，目标语言撞上原文说明这一翻没有意义，
    这时候给中文最可能是他想要的。
    """
    return "en" if _base(dst) == "zh" else "zh-CN"


def _collided(text, res, dst):
    """判断这次翻译是不是等于没翻。

    两种情况都算：引擎检测出的源语言就是目标语言；
    或者译文和原文一字不差（Google 在 sl == tl 时就这么干，
    某些小语种它检测不出来时也会原样返回）。
    """
    if res is None:
        return False
    if _base(res.src) and _base(res.src) == _base(dst):
        return True
    return res.text.strip() == text.strip()


def _run(text, src, dst, mode):
    """按指定模式翻一次。online 内部还有 MyMemory 兜底。"""
    if mode == "online":
        try:
            return _google(text, src, dst)
        except Exception:
            return _mymemory(text, src, dst)
    return _offline(text, src, dst)


def translate(text, src="auto", dst="zh-CN", engine="online"):
    """翻译主入口。engine: online / offline / auto（在线失败自动回落离线）。"""
    text = (text or "").strip()
    if not text:
        raise TranslateError("没有可翻译的文字")

    # 缓存键用调用方原始请求，不能用内部换向后的目标：
    # 换向是内部补救措施，不该让「译成中文」和「译成英文」共用一条缓存。
    ck = (text, src, dst, engine)
    hit = _CACHE.get(ck)
    if hit is not None:
        return hit

    t0 = time.time()
    errors = []

    order = {"online": ["online"], "offline": ["offline"],
             "auto": ["online", "offline"]}[engine]

    for mode in order:
        try:
            res = _run(text, src, dst, mode)

            # 翻完发现目标语言和原文语言撞了（中文系统上划中文句子就是这种），
            # 换个目标再翻一次，别把原文当译文糊弄过去。
            if _collided(text, res, dst):
                alt = _alt_target(dst)
                try:
                    res2 = _run(text, src, alt, mode)
                except Exception:
                    res2 = None
                if res2 is not None and not _collided(text, res2, alt):
                    res2.flipped = True
                    res = res2

            res.elapsed = time.time() - t0
            if len(_CACHE) > _CACHE_MAX:
                _CACHE.clear()
            _CACHE[ck] = res
            return res
        except TranslateError as e:
            errors.append(str(e))
        except Exception as e:
            errors.append("%s: %s" % (type(e).__name__, e))

    raise TranslateError("；".join(errors) if errors else "翻译失败")


def translate_async(text, src, dst, engine, on_done, on_error):
    """后台线程翻译，回调一定在子线程里执行，UI 侧自行 marshal。"""

    def work():
        try:
            on_done(translate(text, src, dst, engine))
        except TranslateError as e:
            on_error(str(e))
        except Exception as e:
            on_error("%s: %s" % (type(e).__name__, e))

    threading.Thread(target=work, daemon=True).start()
