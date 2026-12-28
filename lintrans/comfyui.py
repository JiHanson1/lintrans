# -*- coding: utf-8 -*-
"""ComfyUI 本地生图客户端。

只用 urllib，不加依赖——本来就是为了"本机能用就行"。
流程三段：POST /prompt 提交工作流 → 轮询 /history/<id> → GET /view 取回 PNG。

一个必须交代的坑：SDXL 的 CLIP 只认英文。
把选中的中文原样丢进去，出来的是随机花花图，看着像坏了。
所以中文原文要先翻成英文再当 prompt，这是必要步骤，不是锦上添花。
"""
import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8188"
DEFAULT_CKPT = "sd_xl_base_1.0.safetensors"

NEG = ("text, watermark, signature, blurry, low quality, jpeg artifacts, "
       "deformed, extra limbs, bad anatomy")

STYLE_SUFFIX = {
    # 生图时给个统一画质提词，纯文字 prompt 出来会偏素
    "default": "highly detailed, cinematic lighting, best quality",
}


class ComfyError(Exception):
    pass


def _base(url):
    return (url or DEFAULT_URL).rstrip("/")


def _post(url, path, payload, timeout=30):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(_base(url) + path, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "ignore")[:300]
        except Exception:
            pass
        raise ComfyError("ComfyUI 拒绝请求（HTTP %d）：%s" % (e.code, body))
    except urllib.error.URLError as e:
        raise ComfyError("连不上 ComfyUI（%s）。是不是没启动？" % e.reason)


def _get(url, path, timeout=30):
    try:
        with urllib.request.urlopen(_base(url) + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.URLError as e:
        raise ComfyError("连不上 ComfyUI（%s）" % getattr(e, "reason", e))


def ping(url, timeout=2.5):
    """能不能连上。给设置页做"测试连接"用。"""
    try:
        _get(url, "/system_stats", timeout=timeout)
        return True, ""
    except ComfyError as e:
        return False, str(e)
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def info(url, timeout=4):
    """返回 (设备名, 显存GB, 版本)。取不到就空着。"""
    try:
        d = _get(url, "/system_stats", timeout=timeout)
        dev = (d.get("devices") or [{}])[0]
        name = dev.get("name") or ""
        vram = dev.get("vram_total") or 0
        return name, round(vram / (1024 ** 3), 1), d.get("system", {}).get(
            "comfyui_version", "")
    except Exception:
        return "", 0.0, ""


def checkpoints(url, timeout=8):
    """可用底模列表。ComfyUI 未启动时返回空列表，不抛。"""
    try:
        d = _get(url, "/object_info/CheckpointLoaderSimple", timeout=timeout)
        lst = d["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
        return [x for x in lst if isinstance(x, str)]
    except Exception:
        return []


def workflow(ckpt, pos, neg, w, h, steps, seed, cfg=6.0):
    """最小可用的 SDXL 工作流。节点 id 沿用 ComfyUI 默认编号，好排查。"""
    return {
        "4": {"class_type": "CheckpointLoaderSimple",
              "inputs": {"ckpt_name": ckpt}},
        "5": {"class_type": "EmptyLatentImage",
              "inputs": {"width": int(w), "height": int(h), "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode",
              "inputs": {"text": pos, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode",
              "inputs": {"text": neg, "clip": ["4", 1]}},
        "3": {"class_type": "KSampler",
              "inputs": {"seed": int(seed), "steps": int(steps), "cfg": cfg,
                         "sampler_name": "euler", "scheduler": "normal",
                         "denoise": 1.0, "model": ["4", 0],
                         "positive": ["6", 0], "negative": ["7", 0],
                         "latent_image": ["5", 0]}},
        "8": {"class_type": "VAEDecode",
              "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage",
              "inputs": {"filename_prefix": "lintrans", "images": ["8", 0]}},
    }


def generate(url, prompt, ckpt=DEFAULT_CKPT, size=768, steps=20,
             on_stage=None, timeout=300, seed=None):
    """提交并等图。返回 (png_bytes, 末次进度文案)。

    on_stage(text) 会在提交成功和等待过程中被调用，用来喂浮窗上的状态行。
    """
    prompt = (prompt or "").strip()
    if not prompt:
        raise ComfyError("没有可用的提示词")

    if seed is None:
        seed = random.randint(1, 2 ** 31 - 1)

    pos = "%s, %s" % (prompt, STYLE_SUFFIX["default"]) if prompt else prompt
    wf = workflow(ckpt, pos, NEG, size, size, steps, seed)

    if on_stage:
        on_stage("已提交，排队中" if _queue_depth(url) else "开始生成")

    t0 = time.time()
    r = _post(url, "/prompt", {"prompt": wf})
    pid = r.get("prompt_id")
    if not pid:
        raise ComfyError("ComfyUI 没有返回任务号：%s"
                         % json.dumps(r, ensure_ascii=False)[:200])

    deadline = time.time() + timeout
    last_tick = 0
    while time.time() < deadline:
        try:
            hist = _get(url, "/history/" + pid, timeout=15)
        except ComfyError:
            hist = {}
        if pid in hist:
            item = hist[pid]
            st = item.get("status") or {}
            if st.get("status_str") == "error":
                raise ComfyError("ComfyUI 出图报错，换个提示词试试")
            for _, out in (item.get("outputs") or {}).items():
                for im in out.get("images") or []:
                    blob = _fetch_image(url, im)
                    if blob:
                        return blob, "%.1fs" % (time.time() - t0)
            raise ComfyError("出图成功但没有产物图片")

        # 至少每 1.5 秒刷一次状态，别让浮窗看着像卡死
        el = time.time() - t0
        if on_stage and el - last_tick > 1.5:
            last_tick = el
            on_stage("生成中 %d 秒" % int(el))
        time.sleep(0.5)

    raise ComfyError("等了 %d 秒还没出图。显卡占用太高，或者步数设太多了？"
                     % timeout)


def _queue_depth(url):
    try:
        d = _get(url, "/queue", timeout=4)
        return len(d.get("queue_running") or []) + len(d.get("queue_pending") or [])
    except Exception:
        return 0


def _fetch_image(url, im):
    q = "?filename=%s&subfolder=%s&type=%s" % (
        urllib.parse.quote(im.get("filename", "")),
        urllib.parse.quote(im.get("subfolder", "")),
        urllib.parse.quote(im.get("type", "output")))
    try:
        with urllib.request.urlopen(_base(url) + "/view" + q, timeout=30) as r:
            return r.read()
    except Exception:
        return None
