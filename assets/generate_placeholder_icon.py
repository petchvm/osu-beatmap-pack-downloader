"""Generates assets/icon.ico — an osu!-style pink circle with an exclamation
mark inside, at multiple resolutions. Run once when bootstrapping the repo.

    python assets/generate_placeholder_icon.py
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent / "icon.ico"

OSU_PINK = (255, 102, 171, 255)
WHITE = (255, 255, 255, 255)
SHADOW = (0, 0, 0, 70)


def render(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = max(1, size // 16)
    # Soft shadow
    shadow_off = max(1, size // 32)
    draw.ellipse(
        (pad + shadow_off, pad + shadow_off, size - pad + shadow_off, size - pad + shadow_off),
        fill=SHADOW,
    )
    draw.ellipse((pad, pad, size - pad, size - pad), fill=OSU_PINK)

    text = "!"
    # Pick a chunky font size; fall back to default if no system font.
    font_size = int(size * 0.62)
    try:
        font = ImageFont.truetype("arialbd.ttf", font_size)
    except Exception:
        try:
            font = ImageFont.truetype("DejaVuSans-Bold.ttf", font_size)
        except Exception:
            font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (size - tw) // 2 - bbox[0]
    ty = (size - th) // 2 - bbox[1] - max(1, size // 32)
    draw.text((tx, ty), text, fill=WHITE, font=font)
    return img


def main():
    sizes = [16, 24, 32, 48, 64, 128, 256]
    # Save the 256px version as base; Pillow downsamples to each size in `sizes`.
    base = render(256)
    base.save(OUT, format="ICO", sizes=[(s, s) for s in sizes])
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
