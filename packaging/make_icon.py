"""Export the Taionis Papers artwork's app and web icons."""

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ARTWORK = Path(__file__).with_name("bookmark.png")
WINDOWS_SIZES = [(size, size) for size in (16, 32, 48, 64, 128, 256)]


def menu_bar_template() -> Image.Image:
    """Render the Taionis ribbon and paper in a single template colour."""
    image = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(image)
    ink = (0, 0, 0, 255)
    draw.polygon([(14, 86), (55, 39), (145, 39), (99, 86)], fill=ink)
    draw.polygon([(114, 100), (162, 39), (242, 39), (201, 86), (152, 86),
                  (128, 112), (128, 178), (82, 209), (82, 130)], fill=ink)
    draw.rounded_rectangle((145, 111, 235, 222), radius=16, outline=ink, width=16)
    draw.rectangle((169, 148, 211, 161), fill=ink)
    draw.rectangle((169, 176, 200, 189), fill=ink)
    return image.resize((64, 64), Image.Resampling.LANCZOS)


def main() -> int:
    static = ROOT / "src" / "papermap" / "web" / "static"
    out = ROOT / "build"
    out.mkdir(exist_ok=True)
    with Image.open(ARTWORK) as artwork:
        artwork.resize((512, 512), Image.Resampling.LANCZOS).save(static / "icon.png")
        artwork.save(out / "PaperMap.ico", sizes=WINDOWS_SIZES)
        if sys.platform == "darwin":
            iconset = out / "PaperMap.iconset"
            iconset.mkdir(exist_ok=True)
            for size in (16, 32, 128, 256, 512):
                for scale, suffix in ((1, ""), (2, "@2x")):
                    pixels = size * scale
                    resized = artwork.resize((pixels, pixels), Image.Resampling.LANCZOS)
                    resized.save(iconset / f"icon_{size}x{size}{suffix}.png")
            subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out / "PaperMap.icns")],
                           check=True)
    menu_bar_template().save(static / "tray.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
