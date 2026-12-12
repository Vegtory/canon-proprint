"""Draws the app icon: a sheet of paper with ink patches. Usage: make_icon.py OUT.iconset"""
import os
import sys

from PIL import Image, ImageDraw

S = 2048  # drawn at 2x, scaled down for smooth edges
im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
bg = Image.new("RGBA", (S, S))
d = ImageDraw.Draw(bg)
for y in range(S):
    k = y / S
    d.line([(0, y), (S, y)], fill=(int(62 - 34 * k), int(66 - 36 * k), int(76 - 40 * k), 255))
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((200, 200, S - 200, S - 200), 370, fill=255)
im.paste(bg, (0, 0), mask)
d = ImageDraw.Draw(im)
d.rounded_rectangle((540, 430, 1508, 1618), 28, fill=(250, 249, 246, 255))
inks = [(0, 163, 218), (222, 37, 126), (250, 205, 20), (128, 196, 226), (236, 150, 186), (205, 48, 42),
        (30, 30, 32), (110, 110, 114), (182, 182, 186)]
for i, c in enumerate(inks):
    x, y = 640 + (i % 3) * 262, 530 + (i // 3) * 262
    d.rectangle((x, y, x + 244, y + 244), fill=c + (255,))
for x in range(640, 1409):
    v = int(255 * (x - 640) / 768)
    d.line([(x, 1350), (x, 1500)], fill=(v, v, v, 255))
out = sys.argv[1]
os.makedirs(out, exist_ok=True)
for n in (16, 32, 128, 256, 512):
    for f, suffix in ((1, ""), (2, "@2x")):
        im.resize((n * f, n * f), Image.LANCZOS).save(os.path.join(out, "icon_%dx%d%s.png" % (n, n, suffix)))
