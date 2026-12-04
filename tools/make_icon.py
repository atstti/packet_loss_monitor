"""アプリアイコンを生成する（開発用。Pillow が必要: pip install pillow）。

    python tools/make_icon.py

出力:
  plmon/assets/icon.png   ウィンドウ用（Tk の iconphoto）
  assets/icon.ico         Windows exe 用（16〜256px、小サイズは簡略版）
  assets/icon.icns        macOS app 用（Mac 標準の余白あり）
  assets/icon_preview.png 確認用
"""

import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BG_TOP = (10, 18, 44)        # 濃紺
BG_BOTTOM = (49, 46, 129)    # 藍
LINE_LEFT = (34, 211, 238)   # シアン
LINE_RIGHT = (96, 165, 250)  # 青
LOSS = (244, 63, 94)         # ローズレッド


def _gradient(size, c1, c2, horizontal=False):
    g = Image.linear_gradient("L").resize((size, size))
    if horizontal:
        g = g.rotate(90, expand=False)
        g = g.transpose(Image.FLIP_LEFT_RIGHT)
    return Image.composite(Image.new("RGB", (size, size), c2),
                           Image.new("RGB", (size, size), c1), g)


def _rounded_mask(S, margin, radius):
    m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(m).rounded_rectangle([margin, margin, S - margin, S - margin],
                                        radius=radius, fill=255)
    return m


def draw_icon(size, margin_ratio=0.03, simple=False):
    """size px のアイコン。4倍で描いて縮小（アンチエイリアス）。"""
    S = size * 4
    margin = int(S * margin_ratio)
    inner = S - 2 * margin
    mask = _rounded_mask(S, margin, int(inner * 0.225))

    # 背景: 斜めのグラデーション + 上部の光沢
    # 大きめに作って回転し、中央を切り出す（回転で角に隙間が出ないように）
    big = int(S * 1.5)
    off = (big - S) // 2
    bg = _gradient(big, BG_TOP, BG_BOTTOM).rotate(-35, resample=Image.BICUBIC)
    bg = bg.crop((off, off, off + S, off + S))
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(bg, (0, 0), mask)
    sheen = Image.new("L", (S, S), 0)
    ImageDraw.Draw(sheen).ellipse([-S * 0.3, -S * 0.75, S * 1.3, S * 0.42], fill=22)
    sheen = sheen.filter(ImageFilter.GaussianBlur(S * 0.03))
    sheen = ImageChops.multiply(sheen, mask)
    img = Image.alpha_composite(img, Image.merge("RGBA", [Image.new("L", (S, S), 255)] * 3 + [sheen]))

    def X(fx):
        return margin + inner * fx

    def Y(fy):
        return margin + inner * fy

    # 目盛り線（細かいサイズでは省略）
    if not simple:
        grid = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grid)
        for fy in (0.28, 0.5, 0.72):
            gd.line([X(0.1), Y(fy), X(0.9), Y(fy)], fill=(148, 163, 255, 34), width=max(1, S // 256))
        img = Image.alpha_composite(img, Image.composite(grid, Image.new("RGBA", (S, S)), mask))

    # レイテンシ波形（途中でパケットが抜け落ちる）
    base = 0.56
    left = [(0.08, base), (0.2, base), (0.26, base - 0.05), (0.31, base + 0.04),
            (0.37, base - 0.33), (0.43, base + 0.17), (0.49, base), (0.56, base)]
    right = [(0.74, base), (0.92, base)]
    lw = int(inner * (0.075 if simple else 0.048))

    line_mask = Image.new("L", (S, S), 0)
    ld = ImageDraw.Draw(line_mask)
    for pts in (left, right):
        xy = [(X(a), Y(b)) for a, b in pts]
        ld.line(xy, fill=255, width=lw, joint="curve")
        for x, y in (xy[0], xy[-1]):  # 端を丸く
            ld.ellipse([x - lw / 2, y - lw / 2, x + lw / 2, y + lw / 2], fill=255)

    color = _gradient(S, LINE_LEFT, LINE_RIGHT, horizontal=True).convert("RGBA")
    glow_mask = line_mask.filter(ImageFilter.GaussianBlur(lw * 1.4)).point(lambda v: int(v * 0.85))
    glow = Image.new("RGBA", (S, S), LINE_LEFT + (0,))
    glow.putalpha(glow_mask)
    img = Image.alpha_composite(img, Image.composite(glow, Image.new("RGBA", (S, S)), mask))
    line = color.copy()
    line.putalpha(line_mask)
    img = Image.alpha_composite(img, line)

    # 抜け落ちるパケット（赤）と残像
    cx, cy = X(0.65), Y(base + (0.2 if not simple else 0.17))
    r = inner * (0.062 if not simple else 0.09)
    drop = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    dd = ImageDraw.Draw(drop)
    if not simple:
        for k, a in ((2, 60), (1, 120)):  # 残像（上ほど薄く小さく）
            rr = r * (1 - 0.22 * k)
            yy = cy - r * 1.55 * k
            dd.ellipse([cx - rr, yy - rr, cx + rr, yy + rr], fill=LOSS + (a,))
    dd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=LOSS + (255,))
    halo = drop.split()[3].filter(ImageFilter.GaussianBlur(r * 0.9))
    halo_img = Image.new("RGBA", (S, S), LOSS + (0,))
    halo_img.putalpha(halo.point(lambda v: int(v * 0.8)))
    img = Image.alpha_composite(img, halo_img)
    img = Image.alpha_composite(img, drop)
    # ハイライト
    hl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    hr = r * 0.32
    ImageDraw.Draw(hl).ellipse([cx - r * 0.45 - hr, cy - r * 0.45 - hr, cx - r * 0.45 + hr,
                                cy - r * 0.45 + hr], fill=(255, 255, 255, 150))
    img = Image.alpha_composite(img, hl)

    # 縁取り（暗い背景でも輪郭が分かるように）
    edge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(edge).rounded_rectangle([margin, margin, S - margin, S - margin],
                                           radius=int(inner * 0.225),
                                           outline=(129, 140, 248, 90), width=max(2, S // 170))
    img = Image.alpha_composite(img, edge)
    return img.resize((size, size), Image.LANCZOS)


def main():
    os.makedirs(os.path.join(ROOT, "assets"), exist_ok=True)
    os.makedirs(os.path.join(ROOT, "plmon", "assets"), exist_ok=True)

    def variant(n, margin):
        return draw_icon(n, margin_ratio=margin, simple=n <= 32)

    # ウィンドウ用
    variant(256, 0.03).save(os.path.join(ROOT, "plmon", "assets", "icon.png"))

    # Windows .ico（各サイズを個別に描画）
    ico_sizes = [256, 128, 64, 48, 32, 24, 16]
    imgs = [variant(n, 0.03) for n in ico_sizes]
    imgs[0].save(os.path.join(ROOT, "assets", "icon.ico"),
                 sizes=[(n, n) for n in ico_sizes], append_images=imgs[1:])

    # macOS .icns（Big Sur 以降のグリッド: 1024 中 824 が本体 ≒ 余白 9.8%）
    mac = [variant(n, 0.098) for n in (1024, 512, 256, 128, 64, 32, 16)]
    mac[0].save(os.path.join(ROOT, "assets", "icon.icns"), append_images=mac[1:])

    # 確認用: 明暗の背景に各サイズを並べる
    sizes = [256, 128, 64, 48, 32, 16]
    W = sum(sizes) + 20 * (len(sizes) + 1)
    prev = Image.new("RGBA", (W, 2 * 276 + 20), (255, 255, 255, 255))
    ImageDraw.Draw(prev).rectangle([0, 296, W, 2 * 276 + 20], fill=(30, 30, 30, 255))
    for row, y0 in enumerate((10, 306)):
        x = 20
        for n in sizes:
            im = variant(n, 0.03)
            prev.alpha_composite(im, (x, y0 + (256 - n) // 2))
            x += n + 20
    prev.save(os.path.join(ROOT, "assets", "icon_preview.png"))
    print("generated icons")


if __name__ == "__main__":
    main()
