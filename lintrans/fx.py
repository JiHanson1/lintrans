# -*- coding: utf-8 -*-
"""毛玻璃背景合成 + 缓动动画。

为什么不用 Windows 自带的 Acrylic
--------------------------------
`SetWindowCompositionAttribute` 的 `ACRYLICBLURBEHIND` / `BLURBEHIND`
两种状态在 Tk 窗口上都不产生任何模糊，实测只能给窗口染一层纯色。
原因是 DWM 把合成材质画在客户区**之下**，而 Tk 会把每个控件的背景
刷成不透明实色，那层材质被彻底盖住。Tk 没有逐像素 alpha 的控件，
这条路是堵死的（试过配 `-transparentcolor` 抠色，字会出黑边）。

所以改成自己算：弹出前用 BitBlt 抓窗口背后那块屏幕，高斯虚化，
按「虚化背景 × (1-strength) + 主题色 × strength」压成玻璃。
静态截图对弹出式窗口够用——它不拖不缩，背景在弹出那一刻就定了。
代价是背后内容若在浮窗存活期间大幅变化（比如播视频），玻璃不会跟着变。
对这个工具的用法来说完全无感。

对外只暴露三样东西：capture / frost / panel，外加几个缓动函数和 animate。
"""
import ctypes
import ctypes.wintypes as wt
import math
import time

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

# ------------------------------------------------------------------ 抓屏

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000      # 连分层窗口一起抓，否则某些窗口会挖成黑洞

gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, wt.HDC, ctypes.c_int, ctypes.c_int,
                         wt.DWORD]
gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG),
                ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", wt.DWORD * 3)]


def capture(x, y, w, h):
    """BitBlt 抓屏幕一块，返回 RGB Image；失败返回 None。

    用 GDI 而不是 ImageGrab：ImageGrab 每次都全屏抓再裁，多显示器下
    慢到 30ms+；BitBlt 只读指定矩形，小区域只要 3~5ms。
    """
    w, h = int(w), int(h)
    if w <= 0 or h <= 0:
        return None
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        return None
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    bmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    old = None
    try:
        old = gdi32.SelectObject(hdc_mem, bmp)
        if not gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, int(x), int(y),
                            SRCCOPY | CAPTUREBLT):
            return None

        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        # 负高度 = 自上而下存，省掉一次垂直翻转
        bi.bmiHeader.biHeight = -h
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0          # BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(hdc_mem, bmp, 0, h, buf,
                               ctypes.byref(bi), 0):
            return None
        # BGRX：第 4 个字节是垃圾，所以用 RGB + raw mode 丢掉它。
        # frombytes 会拷贝，比 frombuffer 安全（buffer 随后就被回收了）。
        return Image.frombytes("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
    except Exception:
        return None
    finally:
        try:
            if old:
                gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)
        except Exception:
            pass


# ------------------------------------------------------------------ 玻璃

def _hex_rgb(s, fallback=(255, 255, 255)):
    s = (s or "").lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except Exception:
        return fallback


def _luma(rgb):
    """感知亮度。绿通道权重最大，和人对明暗的感受一致。"""
    r, g, b = rgb
    return 0.299 * r + 0.587 * g + 0.114 * b


def _shift(img, d):
    """整幅加一个亮度偏移 d（可正可负），越界自动夹住。"""
    return img.point(lambda v: max(0, min(255, v + d)))


def frost(img, base, strength=0.42, blur=18, sat=0.88, bright=1.0,
          stabilize=0.92, band=(26, 14)):
    """把截图压成毛玻璃。

    strength 是「往主题色上盖多少」：
      0.0 = 原图直接糊一下，背景颜色完全透出来（很透，文字会难读）
      0.4 = 磨砂玻璃，能看出背后的色块和明暗，但看不清内容
      0.9 = 几乎纯色，只剩一点点氛围
    虚化半径要配着窗口尺寸给，小窗口用 18 会糊成一团，用 12 更均匀。

    sat 默认 0.88（**降**饱和）而不是 1.18（提饱和）：
    真实的磨砂玻璃是"透光不透色"，背景颜色会被洗淡。早期为了让玻璃
    "有颜色"把饱和度往上抬，结果桌面壁纸的草绿被加强得比原图还艳，
    整条工具栏像蒙了张绿玻璃纸，压在玻璃上的深灰字直接糊在绿底里。

    stabilize / band 是**可读性兜底**，不是「把玻璃刷成主题色」：
      玻璃的明度完全由背后内容决定，同一套文字颜色放在白色网页上够清楚、
      放到黑色终端里就完全看不见。所以给明度划一个可接受的区间
      [base_band_lo, base_band_hi]，掉出区间才拉回来，落在区间里一概不动。

      早期版本是把明度直接拉到 base 的明度（浅色主题 ≈ 246），
      结果背后是草绿壁纸时，绿色被洗成 (224,250,222) 的近白色，
      色度从 57 掉到 28——玻璃变成一块白板，"透"的感觉全没了。
      改成区间约束之后，草绿背景稳定在 L≈220 且色度基本保留原样。

      为什么用加法偏移而不是 Brightness 乘法：乘法对纯黑背景无效
      （0 × 任何数 = 0），而深色终端恰好就是暗色的。加法能同时对付
      "背后全白"和"背后全黑"，而且**不改变色度**（三通道同加同减），
      玻璃还能留住背后的色相。

    校正放在与主题色混色**之后**：混色本身会把明度往 base 推，
    放在前面校正一次、混色又推一次，等于校了两次，过头。
    """
    g = img.convert("RGB").filter(ImageFilter.GaussianBlur(blur))

    if sat != 1.0:
        g = ImageEnhance.Color(g).enhance(sat)

    if strength > 0:
        veil = Image.new("RGB", g.size, base)
        g = Image.blend(g, veil, max(0.0, min(1.0, strength)))

    if stabilize > 0:
        try:
            # resize 到 1x1 求均值比遍历像素快两个数量级，精度对亮度够用
            avg = _luma(g.resize((1, 1), Image.BILINEAR).getpixel((0, 0))[:3])
            want = _luma(base)
            lo = want - band[0]
            hi = want + band[1]
            d = 0.0
            if avg < lo:
                d = lo - avg              # 太暗，提亮到下限（保可读）
            elif avg > hi:
                d = hi - avg              # 太亮，压回到上限（防刺眼）
            if abs(d) >= 1.0:
                d = int(max(-255, min(255, d)))
                g = Image.blend(g, _shift(g, d),
                                max(0.0, min(1.0, stabilize)))
        except Exception:
            pass

    if bright != 1.0:
        g = ImageEnhance.Brightness(g).enhance(bright)
    return g


def avg_color(img):
    """图的主色。用来给「盖在玻璃上的控件」取一个贴合的底色。"""
    try:
        small = img.convert("RGB").resize((1, 1), Image.BILINEAR)
        r, g, b = small.getpixel((0, 0))
        return "#%02X%02X%02X" % (r, g, b)
    except Exception:
        return None


def round_mask(w, h, radius):
    """圆角蒙版（L 模式）。radius 是物理像素。"""
    m = Image.new("L", (int(w), int(h)), 0)
    d = ImageDraw.Draw(m)
    r = max(0, min(int(radius), min(w, h) // 2))
    if r <= 0:
        d.rectangle([0, 0, w - 1, h - 1], fill=255)
    else:
        d.rounded_rectangle([0, 0, w - 1, h - 1], radius=r, fill=255)
    return m


def panel(w, h, img, radius=12, base=(255, 255, 255),
          border=None, hi=0.30, shadow=None):
    """合成一张圆角玻璃卡片，返回 RGBA Image。

    border: 1px 描边色，给个比玻璃略亮/略暗的值就有"玻璃边"的折射感
    hi:     顶部内高光强度，模拟光打在圆角上沿
    shadow: 预乘阴影色；None 表示不画
    """
    w, h = int(w), int(h)
    if w <= 0 or h <= 0:
        return None
    card = (img.convert("RGBA") if img is not None
            else Image.new("RGBA", (w, h), base + (255,)))

    if shadow:
        # 内侧压一圈暗角，代替真阴影（窗口已经开着系统阴影时不需要）
        pass

    if hi > 0:
        # 顶部一条从上往下迅速衰减的白，只铺最上面 ~35% 高度。
        # 这是让平面色块"看起来像玻璃"最廉价也最有效的招。
        band = max(2, int(h * 0.35))
        grad = Image.new("L", (1, band), 0)
        for i in range(band):
            t = i / float(band)
            grad.putpixel((0, i), int(255 * hi * (1 - t) ** 2))
        grad = grad.resize((w, band), Image.BILINEAR)
        hl = Image.new("RGBA", (w, h), (255, 255, 255, 0))
        hl.paste(Image.new("RGBA", (w, band), (255, 255, 255, 255)),
                 (0, 0), grad)
        card = Image.alpha_composite(card, hl)

    mask = round_mask(w, h, radius)
    card.putalpha(mask)

    if border:
        # 描边要画在 alpha 裁剪之后，否则圆角外侧会留毛刺
        # border 接受 "#RRGGBB" 或 (r, g, b)——主题色表里是十六进制字符串，
        # 早期实验脚本传的是 tuple，两种都要认，否则一改调用方就崩。
        rgb = _hex_rgb(border) if isinstance(border, str) else tuple(border)[:3]
        d = ImageDraw.Draw(card)
        r = max(0, min(int(radius), min(w, h) // 2))
        d.rounded_rectangle([0, 0, w - 1, h - 1], radius=r,
                            outline=rgb + (255,), width=1)
        card.putalpha(mask)
    return card


def glass_card(x, y, w, h, base_hex, strength=0.42, radius=12,
               blur=18, border=None, hi=0.30, fallback_grad=True,
               sat=0.88, band=(26, 14)):
    """一把梭：抓屏 → 虚化 → 圆角 → 返回 (RGBA Image, 主色)。

    抓不到屏（远程桌面、受保护内容、刚切换过分辨率）时退化成纯色，
    因此调用方不需要写 try/except。

    band 由调用方按主题给：浅色主题是「暗底要提到 246-26=220 以上」，
    深色主题要反过来（亮底要压到 26+14=40 以下），因为前景字是亮色。
    """
    base = _hex_rgb(base_hex)
    w, h = max(1, int(w)), max(1, int(h))
    shot = capture(x, y, w, h)
    if shot is None:
        if not fallback_grad:
            return None, base_hex
        shot = Image.new("RGB", (w, h), base)
        img = shot
    else:
        img = frost(shot, base, strength=strength, blur=blur,
                    sat=sat, band=band)
    card = panel(w, h, img, radius=radius, base=base, border=border, hi=hi)
    return card, avg_color(img)


def to_photo(img, tk_module):
    """RGBA Image → Tk PhotoImage。Tk 8.6 的 PNG 解码支持 alpha。"""
    try:
        from io import BytesIO
        buf = BytesIO()
        img.save(buf, format="PNG")
        return tk_module.PhotoImage(data=buf.getvalue())
    except Exception:
        return None


# ------------------------------------------------------------------ 缓动

def ease_out(t):
    """三次缓出。起步快、收尾慢，界面动效的标准选择。"""
    return 1.0 - (1.0 - t) ** 3


def ease_in(t):
    return t ** 3


def ease_out_back(t, s=1.70158):
    t -= 1.0
    return t * t * ((s + 1) * t + s) + 1.0


def ease_out_quint(t):
    return 1.0 - (1.0 - t) ** 5


def lerp(a, b, t):
    return a + (b - a) * t


def lerp_hex(c1, c2, t):
    """两个 #RRGGBB 之间插值，用来做颜色渐变。"""
    a = _hex_rgb(c1)
    b = _hex_rgb(c2)
    t = max(0.0, min(1.0, t))
    return "#%02X%02X%02X" % tuple(
        int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


# ------------------------------------------------------------------ 动画驱动

class Ticker:
    """在一个 Tk 顶层窗口上跑定时动画。

    Tk 的 after 精度约 15ms，所以别指望 60fps 的丝滑——
    但 170ms 内跑 10 帧已经足够顺滑，而且不会把消息泵堵死。
    每个 Ticker 自己记 token，被 cancel 后旧回调自动失效，
    这样窗口反复弹出不会叠出一堆僵尸动画。
    """

    _seq = 0

    def __init__(self, widget):
        self.widget = widget
        self._token = 0

    def cancel(self):
        self._token += 1

    def run(self, duration_ms, on_frame, on_done=None, fps=60, ease=None):
        """on_frame(p) 收到的是**已过缓动**的 0→1 进度。"""
        Ticker._seq += 1
        token = Ticker._seq
        self._token = token
        t0 = time.time()
        step = max(8, int(1000.0 / max(1, fps)))

        def tick():
            if token != self._token:
                return
            try:
                if not self.widget.winfo_exists():
                    return
            except Exception:
                return
            p = (time.time() - t0) * 1000.0 / max(1, duration_ms)
            p = min(1.0, p)
            try:
                on_frame(ease(p) if ease else p)
            except Exception:
                return
            if p < 1.0:
                try:
                    self.widget.after(step, tick)
                except Exception:
                    pass
            elif on_done:
                try:
                    on_done()
                except Exception:
                    pass

        tick()


def spring_in(top, geometry_at, target_alpha=1.0, dy=8, duration=190,
              on_done=None):
    """通用出场：淡入 + 上滑。geometry_at(offset_y) 负责返回该帧几何。

    窗口必须已经 deiconify，否则改 alpha 不起作用。
    """
    tk = Ticker(top)

    def frame(e):
        try:
            top.attributes("-alpha", max(0.02, target_alpha * e))
            top.geometry(geometry_at(int(round(dy * (1 - e)))))
        except Exception:
            pass

    tk.run(duration, frame, on_done=on_done, ease=ease_out)


def fade_out(top, duration=110, on_done=None):
    """退场：只淡出，不动位置——窗口溜走时位移会显得乱。"""
    try:
        a0 = float(top.attributes("-alpha") or 1.0)
    except Exception:
        a0 = 1.0
    tk = Ticker(top)

    def frame(p):
        try:
            top.attributes("-alpha", max(0.0, a0 * (1.0 - p)))
        except Exception:
            pass

    tk.run(duration, frame, on_done=on_done, ease=ease_in)
