"""小纸鹤应用图标生成器 —— 纯 Python 标准库、纯代码几何绘制、可完全复现。

用法（项目根目录或任意目录均可）：
    python icon-source/make_icon.py

输出（均带透明通道 RGBA、4x 超采样抗锯齿）：
    ICON.PNG                          512x512
    ICON_256.PNG                      256x256
    app/ui/images/icon_256.png        256x256
    app/ui/images/icon_64.png          64x64

设计：圆角矩形蓝底（圆角半径 = 边长的 24%）+ 斜向渐变 + 中心浅蓝圆形底纹
+ 六块多边形组成的白色折纸鹤 + 内描边高光。所有形状与颜色都在本脚本内以
数字定义，不读取任何外部图片、字体、图标库或第三方素材。
"""

import hashlib
import math
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SS = 4  # 超采样倍数

# 画布采用 100x100 的逻辑坐标，便于描述几何
CANVAS = 100.0
CORNER_RADIUS = 24.0  # 圆角半径占正方形边长的 24%（此前为直角）

# 颜色（RGB）
BG_TOP = (37, 99, 235)      # #2563EB 左上底色
BG_BOTTOM = (30, 88, 222)   # 右下略深的蓝，形成轻微渐变
GLOW_BG = (59, 130, 246)    # #3B82F6 中心圆形底纹
SHINE = (96, 165, 250)      # 圆形底纹中心的柔和亮部
WHITE = (255, 255, 255)
LIGHT = (219, 234, 254)     # #DBEAFE
MID = (191, 219, 254)       # #BFDBFE

# 折纸鹤折面多边形（逻辑坐标 0-100）：尾、右翼、身体、左翼、颈、喙
CRANE_POLYGONS = [
    ([(62, 64), (90, 76), (70, 74)], MID),
    ([(50, 52), (90, 36), (64, 66)], LIGHT),
    ([(34, 64), (50, 52), (64, 66), (48, 78)], WHITE),
    ([(34, 64), (10, 38), (50, 52)], WHITE),
    ([(34, 64), (20, 26), (28, 28), (44, 58)], WHITE),
    ([(20, 26), (10, 28), (22, 33)], LIGHT),
]


def _mix(c1, c2, t):
    return c1 + (c2 - c1) * t


def render(size):
    """返回 size*size*4 的 RGBA bytearray（直通 alpha，非预乘）。"""
    big = size * SS
    buf = bytearray(big * big * 4)
    r = CORNER_RADIUS

    # 1) 圆角矩形底 + 渐变 + 中心圆形底纹 + 内描边高光
    for py in range(big):
        y = (py + 0.5) / big * CANVAS
        qy = abs(y - 50.0) - (50.0 - r)
        row = py * big * 4
        for px in range(big):
            x = (px + 0.5) / big * CANVAS
            qx = abs(x - 50.0) - (50.0 - r)
            ox = qx if qx > 0.0 else 0.0
            oy = qy if qy > 0.0 else 0.0
            outside = math.hypot(ox, oy)
            inner = qx if qx > qy else qy
            if inner > 0.0:
                inner = 0.0
            sd = outside + inner - r  # 负值表示在圆角矩形内
            if sd > 0.0:
                continue

            t = (x + y) / (2.0 * CANVAS)
            cr = _mix(BG_TOP[0], BG_BOTTOM[0], t)
            cg = _mix(BG_TOP[1], BG_BOTTOM[1], t)
            cb = _mix(BG_TOP[2], BG_BOTTOM[2], t)

            # 中心圆形底纹（半径 42），带柔和径向亮部
            d = math.hypot(x - 50.0, y - 50.0)
            if d <= 42.0:
                cr, cg, cb = GLOW_BG
                glow = max(0.0, 1.0 - d / 42.0)
                k = 0.28 * glow * glow
                cr = _mix(cr, SHINE[0], k)
                cg = _mix(cg, SHINE[1], k)
                cb = _mix(cb, SHINE[2], k)

            # 内描边高光：距圆角矩形边缘 0~1.4 个逻辑单位内逐渐淡出
            if sd > -1.4:
                k = (1.0 + sd / 1.4) * 0.22
                cr = _mix(cr, 255.0, k)
                cg = _mix(cg, 255.0, k)
                cb = _mix(cb, 255.0, k)

            off = row + px * 4
            buf[off] = int(cr + 0.5)
            buf[off + 1] = int(cg + 0.5)
            buf[off + 2] = int(cb + 0.5)
            buf[off + 3] = 255

    # 2) 折纸鹤：扫描线填充多边形（同样在超采样分辨率下完成）
    for pts, color in CRANE_POLYGONS:
        poly = [(x / CANVAS * big, y / CANVAS * big) for x, y in pts]
        ys = [p[1] for p in poly]
        y0 = max(0, int(min(ys)))
        y1 = min(big, int(math.ceil(max(ys))) + 1)
        for py in range(y0, y1):
            yc = py + 0.5
            xs = []
            for i, (x1, y1p) in enumerate(poly):
                x2, y2p = poly[(i + 1) % len(poly)]
                if (y1p <= yc < y2p) or (y2p <= yc < y1p):
                    xs.append(x1 + (yc - y1p) * (x2 - x1) / (y2p - y1p))
            xs.sort()
            row = py * big * 4
            for a, b in zip(xs[::2], xs[1::2]):
                xa = max(0, int(math.ceil(a - 0.5)))
                xb = min(big, int(math.floor(b - 0.5)) + 1)
                for px in range(xa, xb):
                    off = row + px * 4
                    buf[off] = color[0]
                    buf[off + 1] = color[1]
                    buf[off + 2] = color[2]
                    buf[off + 3] = 255

    # 3) 盒式降采样（按 alpha 加权，避免透明边缘发黑）
    out = bytearray(size * size * 4)
    inv = 1.0 / (SS * SS)
    for y in range(size):
        for x in range(size):
            sr = sg = sb = sa = 0.0
            for yy in range(SS):
                base = ((y * SS + yy) * big + x * SS) * 4
                for xx in range(SS):
                    off = base + xx * 4
                    a = buf[off + 3]
                    if a:
                        w = a / 255.0
                        sr += buf[off] * w
                        sg += buf[off + 1] * w
                        sb += buf[off + 2] * w
                        sa += w
            off = (y * size + x) * 4
            if sa > 0.0:
                out[off] = min(255, int(sr / sa + 0.5))
                out[off + 1] = min(255, int(sg / sa + 0.5))
                out[off + 2] = min(255, int(sb / sa + 0.5))
                out[off + 3] = min(255, int(sa * inv * 255.0 + 0.5))
    return out


def write_png(path, size, rgba):
    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)
        raw.extend(rgba[y * stride:(y + 1) * stride])

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png)


def main():
    targets = [
        ("ICON.PNG", 64),
        ("ICON_256.PNG", 256),
        (os.path.join("app", "ui", "images", "icon_256.png"), 256),
        (os.path.join("app", "ui", "images", "icon_64.png"), 64),
    ]
    results = []
    for rel, px in targets:
        path = os.path.join(ROOT, rel)
        rgba = render(px)
        write_png(path, px, rgba)
        digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
        results.append((rel.replace(os.sep, "/"), px, digest))
        print(f"wrote {rel} {px}x{px} sha256={digest}")
    return results


if __name__ == "__main__":
    main()
