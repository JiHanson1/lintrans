# -*- coding: utf-8 -*-
"""支持的语言表。code 用 Google 引擎的代码，全项目统一用这一套。"""

# (code, 中文名, 本地名, 是否常用于目标)
LANGUAGES = [
    ("auto", "自动检测", "Auto", False),
    ("zh-CN", "中文（简体）", "简体中文", True),
    ("zh-TW", "中文（繁体）", "繁體中文", True),
    ("en", "英语", "English", True),
    ("ja", "日语", "日本語", True),
    ("ko", "韩语", "한국어", True),
    ("fr", "法语", "Français", True),
    ("de", "德语", "Deutsch", True),
    ("es", "西班牙语", "Español", True),
    ("pt", "葡萄牙语", "Português", True),
    ("ru", "俄语", "Русский", True),
    ("it", "意大利语", "Italiano", True),
    ("ar", "阿拉伯语", "العربية", True),
    ("th", "泰语", "ไทย", True),
    ("vi", "越南语", "Tiếng Việt", True),
    ("id", "印尼语", "Bahasa Indonesia", True),
    ("ms", "马来语", "Bahasa Melayu", True),
    ("hi", "印地语", "हिन्दी", True),
    ("tr", "土耳其语", "Türkçe", True),
    ("nl", "荷兰语", "Nederlands", True),
    ("pl", "波兰语", "Polski", True),
    ("uk", "乌克兰语", "Українська", True),
    ("sv", "瑞典语", "Svenska", True),
    ("da", "丹麦语", "Dansk", True),
    ("fi", "芬兰语", "Suomi", True),
    ("no", "挪威语", "Norsk", True),
    ("cs", "捷克语", "Čeština", True),
    ("el", "希腊语", "Ελληνικά", True),
    ("he", "希伯来语", "עברית", True),
    ("fa", "波斯语", "فارسی", True),
    ("ro", "罗马尼亚语", "Română", True),
    ("hu", "匈牙利语", "Magyar", True),
    ("bg", "保加利亚语", "Български", True),
]

_CODE2NAME = {c: n for c, n, _, _ in LANGUAGES}
_CODE2LOCAL = {c: l for c, _, l, _ in LANGUAGES}
TARGET_CHOICES = [(c, n) for c, n, _, t in LANGUAGES if t]

# 离线引擎（Argos）用的 ISO-639-1 两字母码
OFFLINE_ALIAS = {
    "zh-CN": "zh", "zh-TW": "zh", "pt": "pt", "he": "he", "no": "nb",
}


def name(code: str) -> str:
    """代码 → 中文名，未知代码原样返回。"""
    if not code:
        return "未知"
    if code in _CODE2NAME:
        return _CODE2NAME[code]
    base = code.split("-")[0]
    return _CODE2NAME.get(base, code)


def offline_code(code: str) -> str:
    return OFFLINE_ALIAS.get(code, code.split("-")[0])


def detect_by_script(text: str) -> str:
    """离线引擎没有自动检测，用字符区间做一次粗判。"""
    if not text:
        return "en"
    counts = {"zh": 0, "ja": 0, "ko": 0, "ru": 0, "ar": 0, "th": 0, "hi": 0, "en": 0}
    for ch in text:
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF:
            counts["ja"] += 1
        elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
            counts["ko"] += 1
        elif 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            counts["zh"] += 1
        elif 0x0400 <= o <= 0x04FF:
            counts["ru"] += 1
        elif 0x0600 <= o <= 0x06FF:
            counts["ar"] += 1
        elif 0x0E00 <= o <= 0x0E7F:
            counts["th"] += 1
        elif 0x0900 <= o <= 0x097F:
            counts["hi"] += 1
        elif ch.isalpha() and o < 0x250:
            counts["en"] += 1
    # 日文里混有汉字，日语假名出现即判日语
    if counts["ja"] > 0:
        return "ja"
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] > 0 else "en"
