"""Gera o icone personalizado do Music Fetcher (assets/app_icon.ico e assets/app_icon.png)."""

from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

BASE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = BASE_DIR / "assets"
ICO_PATH = ASSETS_DIR / "app_icon.ico"
PNG_PATH = ASSETS_DIR / "app_icon.png"

ICON_SIZES = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def build_master_icon(size: int = 1024) -> Image.Image:
    """Desenha o icone em alta resolucao (1024px) para downsampling super nitido."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 1. Fundo escuro arredondado (#121212 com leve gradiente vertical)
    margin = int(size * 0.04)
    radius = int(size * 0.22)
    bg_mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(bg_mask).rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=radius,
        fill=255,
    )

    bg_grad = Image.new("RGBA", (size, size), (18, 18, 18, 255))
    grad_draw = ImageDraw.Draw(bg_grad)
    top_col = (26, 28, 32)
    bot_col = (14, 15, 18)
    for y in range(size):
        t = y / max(1, size - 1)
        r, g, b = _lerp_color(top_col, bot_col, t)
        grad_draw.line([(0, y), (size, y)], fill=(r, g, b, 255))

    img.paste(bg_grad, (0, 0), bg_mask)

    # 2. Brilho ambiente verde suave atras da nota (#1DB954)
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse(
        [int(size * 0.16), int(size * 0.18), int(size * 0.84), int(size * 0.86)],
        fill=(29, 185, 84, 58),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=int(size * 0.11)))
    glow_clipped = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    glow_clipped.paste(glow, (0, 0), bg_mask)
    img = Image.alpha_composite(img, glow_clipped)

    # 3. Borda interna sutil verde/grafite
    border_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(border_layer).rounded_rectangle(
        [margin + 6, margin + 6, size - margin - 6, size - margin - 6],
        radius=radius - 6,
        outline=(29, 185, 84, 72),
        width=max(4, int(size * 0.012)),
    )
    img = Image.alpha_composite(img, border_layer)

    # 4. Mascara do simbolo principal: nota musical dupla estilizada + barras de equalizador
    fg_mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(fg_mask)

    # Barras de equalizador limpas a esquerda (3 barras arredondadas sem sobrepor a nota)
    bar_w = int(size * 0.052)
    bar_r = bar_w // 2
    bars = [
        (0.155, 0.57, 0.77),
        (0.235, 0.41, 0.77),
        (0.315, 0.50, 0.77),
    ]
    for bx, by_top, by_bot in bars:
        x0 = int(size * bx)
        md.rounded_rectangle(
            [x0, int(size * by_top), x0 + bar_w, int(size * by_bot)],
            radius=bar_r,
            fill=215,
        )

    # Nota musical dupla moderna (bold, limpa e muito legivel em 16px..256px)
    stem_w = int(size * 0.068)
    x1_stem = int(size * 0.52)
    x2_stem = int(size * 0.76)
    y1_top = int(size * 0.26)
    y2_top = int(size * 0.20)
    y1_bot = int(size * 0.71)
    y2_bot = int(size * 0.65)

    # Barra superior inclinada (beam) limpa unindo as duas hastes
    beam_h = int(size * 0.105)
    md.polygon(
        [
            (x1_stem, y1_top),
            (x2_stem + stem_w, y2_top),
            (x2_stem + stem_w, y2_top + beam_h),
            (x1_stem, y1_top + beam_h),
        ],
        fill=255,
    )

    # Hastes verticais
    md.rectangle(
        [x1_stem, y1_top + int(beam_h * 0.5), x1_stem + stem_w, y1_bot],
        fill=255,
    )
    md.rectangle(
        [x2_stem, y2_top + int(beam_h * 0.5), x2_stem + stem_w, y2_bot],
        fill=255,
    )

    # Cabecas das notas (ovais encorpados e bem espacados)
    head_rx = int(size * 0.098)
    head_ry = int(size * 0.082)
    c1x = x1_stem + stem_w - head_rx + int(size * 0.004)
    c1y = y1_bot
    c2x = x2_stem + stem_w - head_rx + int(size * 0.004)
    c2y = y2_bot

    md.ellipse([c1x - head_rx, c1y - head_ry, c1x + head_rx, c1y + head_ry], fill=255)
    md.ellipse([c2x - head_rx, c2y - head_ry, c2x + head_rx, c2y + head_ry], fill=255)

    # 5. Gradiente vibrante estilo Spotify (#26E56A -> #1DB954 -> #169C46)
    fg_grad = Image.new("RGBA", (size, size), (29, 185, 84, 255))
    fg_draw = ImageDraw.Draw(fg_grad)
    g_top = (42, 232, 108)
    g_mid = (29, 185, 84)
    g_bot = (20, 152, 68)
    for y in range(size):
        t = y / max(1, size - 1)
        if t < 0.5:
            col = _lerp_color(g_top, g_mid, t * 2)
        else:
            col = _lerp_color(g_mid, g_bot, (t - 0.5) * 2)
        fg_draw.line([(0, y), (size, y)], fill=(*col, 255))

    # Sombra suave atras do simbolo para profundidade
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow_alpha = fg_mask.point(lambda p: int(p * 0.45))
    shadow.paste((0, 0, 0, 255), (0, int(size * 0.025)), shadow_alpha)
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=int(size * 0.022)))
    img = Image.alpha_composite(img, shadow)

    # Aplica o simbolo verde sobre o fundo
    fg_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    fg_layer.paste(fg_grad, (0, 0), fg_mask)
    img = Image.alpha_composite(img, fg_layer)

    return img


def generate_icons() -> tuple[Path, Path]:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    master = build_master_icon(1024)

    png_256 = master.resize((256, 256), Image.Resampling.LANCZOS)
    png_256.save(PNG_PATH, format="PNG")

    master.save(ICO_PATH, format="ICO", sizes=ICON_SIZES)
    return ICO_PATH, PNG_PATH


if __name__ == "__main__":
    ico, png = generate_icons()
    print(f"[OK] Icone ICO gerado: {ico}")
    print(f"[OK] Icone PNG gerado: {png}")
