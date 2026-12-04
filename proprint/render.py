"""Image loading, colour conversion, layout and CUPS raster generation."""
import os
import subprocess
import tempfile
import io
import uuid

import numpy as np
import tifffile
from PIL import Image, ImageDraw

from . import cups, lcms

MM = 25.4


class SourceImage:
    """An image normalised to uint16 HxWxC (C = 1, 3 or 4) plus its ICC profile."""

    def __init__(self, path, name=None):
        self.path = path
        self.name = name or os.path.basename(path)
        tif = os.path.join(cups.WORKDIR, uuid.uuid4().hex + ".tif")
        # sips (ImageIO) reads JPEG/PNG/TIFF/HEIC/RAW/PSD/WebP... and writes a lossless TIFF,
        # keeping bit depth and the embedded ICC profile untouched.
        r = subprocess.run(["sips", "-s", "format", "tiff", path, "--out", tif], capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(tif):
            raise ValueError("Cannot read image: " + (r.stderr or r.stdout).strip())
        try:
            self._read_tiff(tif)
        finally:
            os.unlink(tif)

    def _read_tiff(self, tif):
        with tifffile.TiffFile(tif) as tf:
            page = tf.pages[0]
            arr = page.asarray()
            if page.planarconfig == 2 and arr.ndim == 3:
                arr = np.moveaxis(arr, 0, -1)
            icc = page.tags.get(34675)
            self.icc = bytes(icc.value) if icc else None
            orient = page.tags.get(274)
            orient = orient.value if orient else 1
            xres = page.tags.get(282)
            self.dpi = None
            if xres:
                num, den = xres.value
                unit = page.tags.get(296)
                unit = unit.value if unit else 2
                if den and num:
                    d = num / den * (2.54 if int(unit) == 3 else 1)
                    if 30 <= d <= 5000:
                        self.dpi = d
            photometric = int(page.photometric)
            extras = len(page.extrasamples) if page.extrasamples else 0
        if arr.ndim == 2:
            arr = arr[:, :, None]
        if arr.dtype == np.uint8:
            arr = arr.astype(np.uint16) * 257
        elif arr.dtype == np.uint16:
            pass
        elif arr.dtype in (np.float32, np.float64, np.float16):
            arr = (np.clip(arr, 0, 1) * 65535 + 0.5).astype(np.uint16)
        elif arr.dtype == bool:
            arr = arr.astype(np.uint16) * 65535
        else:
            raise ValueError("Unsupported sample type %s" % arr.dtype)
        if photometric == 0:  # min-is-white
            arr = 65535 - arr
        ch = arr.shape[2]
        base = ch - extras
        if extras:  # composite alpha onto white
            a = arr[:, :, base:base + 1].astype(np.float32) / 65535
            col = arr[:, :, :base].astype(np.float32)
            white = 0 if photometric == 5 else 65535  # CMYK white is 0
            arr = (col * a + white * (1 - a) + 0.5).astype(np.uint16)
        else:
            arr = arr[:, :, :base]
        if photometric == 3:
            raise ValueError("Palette images are not supported; save as RGB first")
        arr = _orient(arr, orient)
        self.pixels = np.ascontiguousarray(arr)
        ch = self.pixels.shape[2]
        prof = None
        if self.icc:
            try:
                prof = lcms.Profile.from_bytes(self.icc)
                want = {1: lcms.SIG_GRAY, 3: lcms.SIG_RGB, 4: lcms.SIG_CMYK}[ch]
                if prof.colorspace != want:
                    prof = None
            except Exception:
                prof = None
        if prof is None:
            if ch == 4:
                raise ValueError("CMYK image without an embedded profile: cannot be converted accurately")
            if ch == 1:  # untagged greyscale: treat as sRGB grey
                self.pixels = np.repeat(self.pixels, 3, axis=2)
            prof = lcms.Profile.srgb()
            self.profile_name = "sRGB (assumed: no embedded profile)"
        else:
            self.profile_name = prof.description or "embedded profile"
        self.profile = prof

    @property
    def size(self):
        return self.pixels.shape[1], self.pixels.shape[0]


def _orient(a, o):
    o = int(o)
    if o == 2: a = a[:, ::-1]
    elif o == 3: a = a[::-1, ::-1]
    elif o == 4: a = a[::-1]
    elif o == 5: a = np.swapaxes(a, 0, 1)
    elif o == 6: a = np.rot90(a, -1)
    elif o == 7: a = np.rot90(a, 1)[::-1]
    elif o == 8: a = np.rot90(a, 1)
    return a


def user_crop_box(img, crop):
    """crop = [left, top, right, bottom] as fractions of the (orientation-corrected) image."""
    W, H = img.size
    l, t, r, b = (crop or [0, 0, 1, 1])
    l, r = sorted((min(max(l, 0), 1), min(max(r, 0), 1)))
    t, b = sorted((min(max(t, 0), 1), min(max(b, 0), 1)))
    x0, y0 = int(round(l * W)), int(round(t * H))
    x1, y1 = max(x0 + 1, int(round(r * W))), max(y0 + 1, int(round(b * H)))
    return x0, y0, min(x1, W), min(y1, H)


def margins_px(border, dpi):
    """border: one number (mm, all sides) or [top, right, bottom, left] in mm."""
    if isinstance(border, (list, tuple)):
        vals = [float(v or 0) for v in (list(border) + [0, 0, 0, 0])[:4]]
    else:
        vals = [float(border or 0)] * 4
    return [int(round(max(0.0, v) / MM * dpi)) for v in vals]


def layout(src_w, src_h, src_dpi, area_w, area_h, dpi, st):
    """Work out placement in printer pixels within the printable area.

    st keys: fit (fit|fill|actual|width), rotate (auto|none|90), border_mm (number or [t, r, b, l]),
    scale_pct (actual), zoom_pct (fit/fill), width_mm (width), align_x / align_y (0 = left/top,
    0.5 = centre, 1 = right/bottom), offset_x_mm, offset_y_mm (relative to the aligned position).
    Returns rot, crop (in rotated, user-cropped source px), dst (visible rect), full (whole image rect).
    """
    mode = st.get("fit", "fit")
    mt, mr, mb, ml = margins_px(st.get("border_mm"), dpi)
    aw, ah = max(1, area_w - ml - mr), max(1, area_h - mt - mb)
    rotate = st.get("rotate", "auto")
    rot = rotate == "90" or (rotate == "auto" and src_w != src_h and (src_w > src_h) != (aw > ah))
    iw, ih = (src_h, src_w) if rot else (src_w, src_h)
    if mode == "actual":
        s = dpi / (src_dpi or 300.0) * float(st.get("scale_pct") or 100) / 100.0
    elif mode == "width":
        s = (float(st.get("width_mm") or 100) / MM * dpi) / iw
    else:
        base = max(aw / iw, ah / ih) if mode == "fill" else min(aw / iw, ah / ih)
        s = base * float(st.get("zoom_pct") or 100) / 100.0
    tw, th = iw * s, ih * s
    axf = min(max(float(st.get("align_x", 0.5) if st.get("align_x") is not None else 0.5), 0.0), 1.0)
    ayf = min(max(float(st.get("align_y", 0.5) if st.get("align_y") is not None else 0.5), 0.0), 1.0)
    ox = float(st.get("offset_x_mm") or 0) / MM * dpi
    oy = float(st.get("offset_y_mm") or 0) / MM * dpi
    x0 = ml + (aw - tw) * axf + ox
    y0 = mt + (ah - th) * ayf + oy
    if mode == "fill":  # keep the area covered: only pan within the overflow
        x0 = min(max(x0, ml + aw - tw), ml)
        y0 = min(max(y0, mt + ah - th), mt)
        ox, oy = x0 - (ml + (aw - tw) * axf), y0 - (mt + (ah - th) * ayf)
    vx0, vy0 = max(x0, ml), max(y0, mt)
    vx1, vy1 = min(x0 + tw, ml + aw), min(y0 + th, mt + ah)
    visible = vx1 - vx0 >= 1 and vy1 - vy0 >= 1
    if not visible:
        vx0, vy0, vx1, vy1 = ml, mt, ml + 1, mt + 1
    crop = ((vx0 - x0) / s, (vy0 - y0) / s, (vx1 - x0) / s, (vy1 - y0) / s)
    dst = (int(round(vx0)), int(round(vy0)), max(1, int(round(vx1 - vx0))), max(1, int(round(vy1 - vy0))))
    return {"rot": rot, "crop": crop, "dst": dst, "scale": s, "visible": visible,
            "full": (x0, y0, tw, th), "avail": (ml, mt, aw, ah), "vis": (vx0, vy0, vx1 - vx0, vy1 - vy0),
            "offset_x_mm": ox / dpi * MM, "offset_y_mm": oy / dpi * MM,
            "print_w_mm": tw / dpi * MM, "print_h_mm": th / dpi * MM,
            "effective_ppi": dpi / s if s else 0,
            "cropped": (vx1 - vx0) < tw - 1 or (vy1 - vy0) < th - 1}


def _oriented(img, st):
    """User crop, then print rotation (90° counter-clockwise)."""
    x0, y0, x1, y1 = user_crop_box(img, st.get("crop"))
    a = img.pixels[y0:y1, x0:x1]
    return a, (x1 - x0, y1 - y0)


def _crop_src(img, lay, st):
    a, _ = _oriented(img, st)
    if lay["rot"]:
        a = np.rot90(a, 1)
    x0, y0, x1, y1 = lay["crop"]
    H, W = a.shape[:2]
    xi0, yi0 = max(0, int(np.floor(x0))), max(0, int(np.floor(y0)))
    xi1, yi1 = min(W, int(np.ceil(x1))), min(H, int(np.ceil(y1)))
    return np.ascontiguousarray(a[yi0:yi1, xi0:xi1]), (x0 - xi0, y0 - yi0, x1 - xi0, y1 - yi0)


def _resize16(a, size, box):
    """High quality resize of uint16 HxWxC, channel by channel in float."""
    w, h = size
    out = np.empty((h, w, a.shape[2]), dtype=np.uint16)
    for c in range(a.shape[2]):
        im = Image.fromarray(a[:, :, c].astype(np.float32), mode="F")
        r = im.resize((w, h), Image.LANCZOS, box=box)
        out[:, :, c] = np.clip(np.asarray(r) + 0.5, 0, 65535).astype(np.uint16)
    return out


def _layout_for(img, st, info):
    _, (sw, sh) = _oriented(img, st)
    return layout(sw, sh, img.dpi, info["width"], info["height"], info["dpi"][0], st)


def render_page(img, st, hdr, progress=None):
    """Produce the printer-RGB uint16 array for the printable area. progress(fraction) is optional."""
    progress = progress or (lambda f: None)
    info = cups.header_info(hdr)
    W, H = info["width"], info["height"]
    lay = _layout_for(img, st, info)
    if not lay["visible"]:
        raise ValueError("The image is positioned completely off the paper")
    src, box = _crop_src(img, lay, st)
    progress(0.1)
    if st["profile_path"]:  # colour-managed: source -> printer ICC, 16-bit
        dst_prof = lcms.Profile.from_file(st["profile_path"])
        conv = lcms.transform(src, img.profile, dst_prof, st["intent"], st["bpc"])
    else:  # no colour management (profiling targets): send numbers as-is
        if src.shape[2] == 4:
            raise ValueError("'No colour management' needs an RGB or greyscale image, not CMYK")
        conv = src
    del src
    progress(0.6)
    x, y, w, h = lay["dst"]
    w, h = min(w, W - x), min(h, H - y)
    placed = _resize16(conv, (w, h), box)
    if placed.shape[2] == 1:
        placed = np.repeat(placed, 3, axis=2)
    del conv
    progress(0.95)
    page = np.full((H, W, 3), 65535, dtype=np.uint16)  # paper white = no ink
    page[y:y + h, x:x + w] = placed
    return page, lay


def write_raster(path, hdr, page, copies=1, progress=None):
    info = cups.header_info(hdr)
    assert page.shape == (info["height"], info["width"], 3)
    assert info["bpc"] == 16 and info["colors"] == 3 and info["bytes_per_line"] == info["width"] * 6
    data = page.astype("<u2", copy=False)
    n = max(1, copies)
    with open(path, "wb") as f:
        for c in range(n):
            f.write(hdr)
            for y in range(0, page.shape[0], 256):
                f.write(data[y:y + 256].tobytes())
                if progress and y % 2048 == 0:
                    progress((c + y / page.shape[0]) / n)


GAMUT_ALARM = (65535, 0, 65535)  # magenta: stands out in almost any photo


def _to_srgb8(a, img, st=None):
    srgb = lcms.Profile.srgb()
    if st and st.get("profile_path") and st.get("proof", True):
        prt = lcms.Profile.from_file(st["profile_path"])
        return lcms.transform(a, img.profile, srgb, st["intent"], st["bpc"], proof=prt, out8=True,
                              paper_white=bool(st.get("paper_white")),
                              gamut_alarm=GAMUT_ALARM if st.get("gamut") else None)
    if st and st.get("profile_path"):  # proof off: the original image as the screen shows it
        return lcms.transform(a, img.profile, srgb, "relative", True, out8=True)
    if st is not None:  # no colour management: show numbers as they are
        b = (a >> 8).astype(np.uint8)
        return b if b.shape[2] == 3 else np.repeat(b[:, :, :1], 3, axis=2)
    return lcms.transform(a, img.profile, srgb, "perceptual", True, out8=True)


def _small(a, w, h):
    step = max(1, int(min(a.shape[1] / max(w, 1), a.shape[0] / max(h, 1)) / 2))
    if step > 1:
        a = a[::step, ::step]
    return _resize16(np.ascontiguousarray(a), (max(1, w), max(1, h)), None)


def thumbnail(img, max_px=1400):
    """Whole image (no crop), sRGB, for the crop editor."""
    W, H = img.size
    k = min(1.0, max_px / max(W, H))
    rgb8 = _to_srgb8(_small(img.pixels, int(W * k), int(H * k)), img)
    buf = io.BytesIO()
    Image.fromarray(rgb8).save(buf, "JPEG", quality=88)
    return buf.getvalue()


def page_geo(st, page_info, hdr):
    """Paper, printable area and margin box in points, without an image (for the empty page)."""
    info = cups.header_info(hdr)
    dpi = info["dpi"][0]
    l, b, r, t = info["imageable_pt"]
    page_w, page_h = page_info["w_pt"], page_info["h_pt"]
    hdr_w, hdr_h = info["page_pt"]
    px2pt = 72.0 / dpi
    ox, oy = l - (hdr_w - page_w) / 2, (hdr_h - t) - (hdr_h - page_h) / 2
    mt, mr, mb, ml = margins_px(st.get("border_mm"), dpi)
    W, H = info["width"], info["height"]
    return {"page": [page_w, page_h], "printable": [ox, oy, W * px2pt, H * px2pt],
            "avail": [ox + ml * px2pt, oy + mt * px2pt, max(1, W - ml - mr) * px2pt, max(1, H - mt - mb) * px2pt]}


def preview(img, st, page_info, hdr, max_px=1600):
    """Soft-proofed image (whole, user-cropped, rotated) plus page geometry in points."""
    info = cups.header_info(hdr)
    dpi = info["dpi"][0]
    lay = _layout_for(img, st, info)
    a, _ = _oriented(img, st)
    if lay["rot"]:
        a = np.rot90(a, 1)
    fx, fy, fw, fh = lay["full"]
    k = min(1.0, max_px / max(fw, fh), 1.0)
    pw, ph = max(1, int(round(fw * k))), max(1, int(round(fh * k)))
    # Shrink first (on the strided view, no full-size copy), and keep the result: moving the photo or
    # changing colour settings then only redoes the colour transform.
    key = (tuple(st.get("crop") or ()), lay["rot"], pw, ph)
    cached = getattr(img, "_preview_src", None)
    if cached and cached[0] == key:
        small = cached[1]
    else:
        small = _small(a, pw, ph)
        img._preview_src = (key, small)
    rgb8 = _to_srgb8(small, img, st)
    buf = io.BytesIO()
    Image.fromarray(rgb8).save(buf, "JPEG", quality=90)
    l, b, r, t = info["imageable_pt"]
    page_w, page_h = page_info["w_pt"], page_info["h_pt"]
    hdr_w, hdr_h = info["page_pt"]  # borderless: the driver's page is the paper plus a bleed
    px2pt = 72.0 / dpi
    ox = l - (hdr_w - page_w) / 2      # printable area origin (top-left), in pt from the paper's corner
    oy = (hdr_h - t) - (hdr_h - page_h) / 2
    ax, ay, aw, ah = lay["avail"]
    geo = {
        "page": [page_w, page_h],
        "printable": [ox, oy, info["width"] * px2pt, info["height"] * px2pt],
        "avail": [ox + ax * px2pt, oy + ay * px2pt, aw * px2pt, ah * px2pt],
        "image": [ox + fx * px2pt, oy + fy * px2pt, fw * px2pt, fh * px2pt],
        "visible": [ox + lay["vis"][0] * px2pt, oy + lay["vis"][1] * px2pt, lay["vis"][2] * px2pt,
                    lay["vis"][3] * px2pt],
    }
    return buf.getvalue(), lay, geo
