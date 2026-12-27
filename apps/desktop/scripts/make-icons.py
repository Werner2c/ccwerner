"""Generate CCWerner app icons (black tile + white CC mark)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SIZE = 1024
OUT = Path(__file__).resolve().parents[1] / "src-tauri" / "icons"
OUT.mkdir(parents=True, exist_ok=True)


def font(size: int) -> ImageFont.FreeTypeFont:
    for name in ("segoeuib.ttf", "arialbd.ttf", "seguisb.ttf"):
        path = Path("C:/Windows/Fonts") / name
        if path.exists():
            return ImageFont.truetype(str(path), size)
    raise SystemExit("No suitable bold font found in C:/Windows/Fonts")


icon = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
gradient = Image.new("RGBA", (SIZE, SIZE))
top = (58, 58, 60)
bottom = (22, 22, 24)
pixels = gradient.load()
for y in range(SIZE):
    t = y / (SIZE - 1)
    color = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3)) + (255,)
    for x in range(SIZE):
        pixels[x, y] = color

mask = Image.new("L", (SIZE, SIZE), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, SIZE - 1, SIZE - 1), radius=288, fill=255)
icon.paste(gradient, (0, 0), mask)

draw = ImageDraw.Draw(icon)
text = "CC"
mark_font = font(470)
bbox = draw.textbbox((0, 0), text, font=mark_font)
width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
x = (SIZE - width) / 2 - bbox[0] - 10
y = (SIZE - height) / 2 - bbox[1] - 4
draw.text((x, y), text, font=mark_font, fill=(255, 255, 255, 255))

for size, name in ((32, "32x32.png"), (128, "128x128.png"), (256, "128x128@2x.png")):
    icon.resize((size, size), Image.Resampling.LANCZOS).save(OUT / name)

icon.save(OUT / "icon.ico", format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
icon.resize((512, 512), Image.Resampling.LANCZOS).save(OUT / "icon.png")
print(f"icons written to {OUT}")
