# -*- coding: utf-8 -*-
"""生成认知智能体桌面图标：渐变圆角方块 + 认 + 神经节点。"""
import math
import os

from PIL import Image, ImageDraw, ImageFont, ImageFilter

OUT_DIR = r"d:\hello-agents-main\my-agent"
S = 512  # 超采样尺寸


def rounded_mask(size, radius):
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def gradient(size, c1, c2, angle_deg=135):
    """对角渐变。"""
    img = Image.new("RGB", (size, size), c1)
    px = img.load()
    ang = math.radians(angle_deg)
    dx, dy = math.cos(ang), math.sin(ang)
    # 沿渐变方向的投影范围
    corners = [(0, 0), (size, 0), (0, size), (size, size)]
    projs = [x * dx + y * dy for x, y in corners]
    lo, hi = min(projs), max(projs)
    for y in range(size):
        for x in range(size):
            t = (x * dx + y * dy - lo) / (hi - lo)
            px[x, y] = lerp(c1, c2, t)
    return img


def main():
    # 1) 渐变底（深蓝 → 青）
    base = gradient(S, (29, 78, 216), (13, 148, 136))
    dr = ImageDraw.Draw(base)

    # 2) 左上角柔光高光
    glow = Image.new("L", (S, S), 0)
    gd = ImageDraw.Draw(glow)
    gd.ellipse([-180, -220, 360, 300], fill=120)
    glow = glow.filter(ImageFilter.GaussianBlur(90))
    white_layer = Image.new("RGB", (S, S), (255, 255, 255))
    base = Image.composite(white_layer, base, glow.point(lambda v: int(v * 0.35)))

    dr = ImageDraw.Draw(base)

    # 3) 神经节点装饰（右上角三节点两连线，白色）
    nodes = [(392, 100), (442, 150), (398, 196)]
    for (x1, y1), (x2, y2) in zip(nodes, nodes[1:]):
        dr.line([x1, y1, x2, y2], fill=(255, 255, 255), width=6)
    for x, y in nodes:
        dr.ellipse([x - 12, y - 12, x + 12, y + 12], fill=(255, 255, 255))

    # 4) 主字「认」（微软雅黑 Bold）
    font = None
    for fp in (r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc",
               r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.isfile(fp):
            try:
                font = ImageFont.truetype(fp, 250)
                break
            except OSError:
                continue
    if font is None:
        font = ImageFont.load_default()
    text = "认"
    tb = dr.textbbox((0, 0), text, font=font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    tx = (S - tw) / 2 - tb[0] - 14
    ty = (S - th) / 2 - tb[1] + 22
    # 柔和投影
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.text((tx + 5, ty + 9), text, font=font, fill=(0, 30, 40, 110))
    sh = sh.filter(ImageFilter.GaussianBlur(7))
    base = Image.alpha_composite(base.convert("RGBA"), sh)
    dr = ImageDraw.Draw(base)
    dr.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))

    # 5) 圆角裁剪
    mask = rounded_mask(S, 118)
    final = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    final.paste(base, (0, 0), mask)
    # 细微内描边，边缘更精致
    ImageDraw.Draw(final).rounded_rectangle(
        [2, 2, S - 3, S - 3], radius=116, outline=(255, 255, 255, 70), width=3
    )

    png_path = os.path.join(OUT_DIR, "app_icon_preview.png")
    final.resize((256, 256), Image.LANCZOS).save(png_path)

    ico_path = os.path.join(OUT_DIR, "app.ico")
    final.save(ico_path, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print("SAVED", ico_path, os.path.getsize(ico_path), "bytes")
    print("PREVIEW", png_path)


if __name__ == "__main__":
    main()
