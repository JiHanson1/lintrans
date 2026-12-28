# -*- coding: utf-8 -*-
"""搜索：把选中的词丢进浏览器。

不做内嵌浏览器——用系统默认浏览器打开搜索页，登录态、插件、书签全是用户自己的，
比自己塞一个 WebView 靠谱得多。
"""
import urllib.parse
import webbrowser

ENGINES = (
    ("baidu", "百度", "https://www.baidu.com/s?wd=%s"),
    ("google", "谷歌", "https://www.google.com/search?q=%s"),
    ("bing", "必应", "https://www.bing.com/search?q=%s"),
    ("sogou", "搜狗", "https://www.sogou.com/web?query=%s"),
)

_BY_KEY = {k: (name, tpl) for k, name, tpl in ENGINES}


def url_for(text, engine="baidu"):
    key = (engine or "baidu").lower()
    name, tpl = _BY_KEY.get(key, _BY_KEY["baidu"])
    q = urllib.parse.quote((text or "").strip())
    return tpl % q


def open_search(text, engine="baidu"):
    """返回 (是否成功, 说明)。"""
    text = (text or "").strip()
    if not text:
        return False, "没有可搜索的文字"
    # 太长的文字不适合直接当 query，截一下
    if len(text) > 200:
        text = text[:200]
    try:
        webbrowser.open(url_for(text, engine), new=2)
        return True, ""
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)
