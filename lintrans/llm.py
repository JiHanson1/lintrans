# -*- coding: utf-8 -*-
"""解释器：把选中的词/句子讲清楚。

两条路都走 OpenAI 兼容协议，所以代码只有一套：
- 本地 LM Studio（默认 http://127.0.0.1:1234/v1），不联网、不要钱
- 任何在线 OpenAI 兼容服务（改 base_url + api_key + model 就行）

实测结论（2026-12-12，qwen3-14b / qwen2.5-0.5b）：
0.5b 那个小模型不能用——把 Serendipity 解释成《简·爱》，中文原文还爱原样返回。
所以默认模型写 14b，模型名让用户在设置里挑，别替他猜。
"""
import json
import time
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:1234/v1"
DEFAULT_MODEL = "qwen3-14b"

SYSTEM = (
    "你是一个精准的词义与背景解释助手。用中文回答，不客套、不重复原文。"
    "如果原文是一个词：先给一句话定义，再列出 1-2 个关键用法或易错点。"
    "如果原文是一句话或一段话：先说它讲的核心是什么，再补必要的背景或含义。"
    "总长度控制在 120 字以内，用短句，不用 markdown 标题和列表符号。"
)


class LLMError(Exception):
    pass


def _base(url):
    u = (url or DEFAULT_URL).rstrip("/")
    if not u.endswith("/v1"):
        u += "/v1"
    return u


def _headers(api_key=""):
    h = {"Content-Type": "application/json"}
    if api_key:
        h["Authorization"] = "Bearer " + api_key
    return h


_model_cache = {}      # url -> (时间戳, 模型名列表)


def models(url, api_key="", timeout=4, cached=0):
    """列出该服务可用的模型名。连不上返回空列表，不抛。

    cached 给个秒数就复用刚才的结果，省掉每次解释前多一次网络往返。
    """
    key = (_base(url), bool(api_key))
    if cached:
        hit = _model_cache.get(key)
        if hit and time.time() - hit[0] < cached:
            return list(hit[1])
    req = urllib.request.Request(_base(url) + "/models",
                                 headers=_headers(api_key))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        lst = [m.get("id") for m in (d.get("data") or []) if m.get("id")]
        _model_cache[key] = (time.time(), lst)
        return list(lst)
    except Exception:
        return []


def resolve(url, want, api_key=""):
    """核对模型名是否真在服务上，返回 (实际要用的模型名, 提示语)。

    为什么需要这层：LM Studio 只要已经加载了模型，就会**忽略请求里的 model 字段**——
    填一个不存在的模型名照样返回 200，拿当前加载的那个回答。
    结果就是用户以为在用 A，实际在用 B，而且毫无提示。
    所以发请求前先对一眼名单，对不上就换一个能用的，并把话说清楚。
    """
    want = want or DEFAULT_MODEL
    lst = models(url, api_key, cached=60)
    if not lst:
        return want, ""             # 拿不到名单就不瞎猜，交给 explain 去报真实错误
    if want in lst:
        return want, ""
    pick = lst[0]
    return pick, ("服务上没有模型「%s」，已改用「%s」" % (want, pick))


def ping(url, api_key="", timeout=3):
    try:
        lst = models(url, api_key, timeout=timeout)
        if lst:
            return True, "可用模型 %d 个" % len(lst)
        return False, "服务有响应但没加载模型"
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def explain(text, url=DEFAULT_URL, model=DEFAULT_MODEL, api_key="",
            timeout=120, on_first_token=None):
    """要一段解释。阻塞调用，调用方放子线程里跑。"""
    text = (text or "").strip()
    if not text:
        raise LLMError("没有可解释的文字")
    if len(text) > 2000:
        text = text[:2000] + "…"

    payload = {
        "model": model or DEFAULT_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": "请解释：" + text},
        ],
        "temperature": 0.3,
        "max_tokens": 500,
        "stream": False,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(_base(url) + "/chat/completions", data=data,
                                 headers=_headers(api_key))
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "ignore")[:400]
        except Exception:
            pass
        # 服务端一般会在 error.message 里写人话，优先拿它，别直接把 JSON 甩给用户
        detail = ""
        try:
            detail = (json.loads(body).get("error") or {}).get("message") or ""
        except Exception:
            detail = ""
        if not detail:
            detail = body
        low = detail.lower()
        if e.code in (400, 404) and ("model" in low or "load" in low):
            raise LLMError("模型「%s」用不了：%s"
                           % (model or DEFAULT_MODEL, detail[:160]))
        raise LLMError("解释请求被拒（HTTP %d）：%s" % (e.code, detail[:200]))
    except urllib.error.URLError as e:
        raise LLMError("连不上解释服务（%s）。确认 LM Studio 开着、"
                       "Local Server 已启动。" % getattr(e, "reason", e))
    except TimeoutError:
        raise LLMError("等了解释 %d 秒还没回。模型太大了，换个小的或者调高超时。"
                       % timeout)

    try:
        msg = d["choices"][0]["message"]["content"]
    except (KeyError, IndexError):
        raise LLMError("解释服务返回的格式看不懂：%s"
                       % json.dumps(d, ensure_ascii=False)[:200])

    return (msg or "").strip(), time.time() - t0


def explain_async(text, url, model, api_key, on_done, on_error):
    """和 engine.translate_async 一样的手感：回调在子线程，调用方自己 post 回主线程。"""
    import threading

    def run():
        try:
            content, dt = explain(text, url, model, api_key)
            if not content:
                raise LLMError("模型返回了空白，换个模型试试")
            on_done(content, dt)
        except LLMError as e:
            on_error(str(e))
        except Exception as e:
            on_error("%s: %s" % (type(e).__name__, e))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t
