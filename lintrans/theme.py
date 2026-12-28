# -*- coding: utf-8 -*-
"""主题与配色。两套配色都保证对比度，不用第三方 UI 库。"""

LIGHT = {
    "name": "light",
    "bg": "#FFFFFF",
    "bg_soft": "#F7F8FA",
    "border": "#E4E6EB",
    "fg": "#1A1D21",
    "fg_sub": "#6B7280",
    "fg_faint": "#9CA3AF",
    "accent": "#2563EB",
    "accent_soft": "#EFF4FF",
    "hover": "#F2F3F5",
    "chip": "#F2F3F5",
    "chip_fg": "#3F4650",
    "sel": "#DCE6FF",
    "err": "#C2410C",
    "shadow": "#D0D4DA",
    # 玻璃底色：往这个色上虚化，决定玻璃的冷暖。
    # 浅色主题用略偏蓝的白，玻璃才像"磨砂玻璃"而不是"蒙了层灰"。
    "glass_base": "#F4F7FB",
    "glass_border": "#FFFFFF",
    # 玻璃明度可接受区间 (低于 base 多少, 高于 base 多少)。
    # 浅色主题是深字压浅底，所以只允许「比 base 暗一点点」，
    # 暗过 26 级文字就开始糊；亮的那侧给 14 级余量，防止某些壁纸
    # 把玻璃顶成刺眼的纯白。
    "glass_band": (26, 14),
}

DARK = {
    "name": "dark",
    "bg": "#1E2126",
    "bg_soft": "#262A31",
    "border": "#343941",
    "fg": "#EDEFF2",
    "fg_sub": "#A0A6B0",
    "fg_faint": "#787F8A",
    "accent": "#6E9BFF",
    "accent_soft": "#2A3446",
    "hover": "#2C313A",
    "chip": "#2C313A",
    "chip_fg": "#C6CBD4",
    "sel": "#33405A",
    "err": "#F08A5D",
    "shadow": "#0E1013",
    "glass_base": "#171A20",
    "glass_border": "#5A6270",
    # 深色主题反过来：亮字压暗底，所以只允许「比 base 亮一点点」，
    # 亮过 20 级白字就开始糊在底上（白色网页透进来最危险）。
    "glass_band": (14, 20),
}

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"


def resolve(theme, is_dark_system=False):
    if theme == "dark":
        return DARK
    if theme == "system":
        return DARK if is_dark_system else LIGHT
    return LIGHT


def system_is_dark():
    """读注册表判断系统深色模式，失败就当浅色。"""
    try:
        import winreg
        k = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        v, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
        winreg.CloseKey(k)
        return v == 0
    except Exception:
        return False
