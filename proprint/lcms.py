"""Minimal ctypes binding to LittleCMS 2 (16-bit, high-precision transforms)."""
import ctypes
import ctypes.util
import glob
import os
import sys

import numpy as np


def _load():
    # The packaged app always uses the copy it ships with, whatever this Mac has installed.
    cands = [] if getattr(sys, "frozen", False) else ["/opt/homebrew/lib/liblcms2.2.dylib",
                                                      "/usr/local/lib/liblcms2.2.dylib"]
    try:  # Pillow ships its own copy
        import PIL
        cands += glob.glob(os.path.join(os.path.dirname(PIL.__file__), ".dylibs", "liblcms2*.dylib"))
    except Exception:
        pass
    found = ctypes.util.find_library("lcms2")
    if found:
        cands.append(found)
    for c in cands:
        if c and os.path.exists(c):
            return ctypes.CDLL(c)
    raise RuntimeError("LittleCMS 2 (liblcms2) not found. Install it with: brew install little-cms2")


_L = _load()
_vp = ctypes.c_void_p
_u32 = ctypes.c_uint32
_L.cmsOpenProfileFromMem.restype = _vp
_L.cmsOpenProfileFromMem.argtypes = [ctypes.c_char_p, _u32]
_L.cmsCreate_sRGBProfile.restype = _vp
_L.cmsCreateTransform.restype = _vp
_L.cmsCreateTransform.argtypes = [_vp, _u32, _vp, _u32, _u32, _u32]
_L.cmsCreateProofingTransform.restype = _vp
_L.cmsCreateProofingTransform.argtypes = [_vp, _u32, _vp, _u32, _vp, _u32, _u32, _u32]
_L.cmsDoTransform.argtypes = [_vp, _vp, _vp, _u32]
_L.cmsDeleteTransform.argtypes = [_vp]
_L.cmsCloseProfile.argtypes = [_vp]
_L.cmsGetColorSpace.argtypes = [_vp]
_L.cmsGetColorSpace.restype = _u32
_L.cmsGetDeviceClass.argtypes = [_vp]
_L.cmsGetDeviceClass.restype = _u32
_L.cmsGetProfileInfoASCII.argtypes = [_vp, _u32, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, _u32]
_L.cmsGetProfileInfoASCII.restype = _u32
_L.cmsSetAlarmCodes.argtypes = [ctypes.POINTER(ctypes.c_uint16 * 16)]

# Pixel formats (lcms2.h)
TYPE_RGB_8 = (4 << 16) | (3 << 3) | 1
TYPE_RGB_16 = (4 << 16) | (3 << 3) | 2
TYPE_GRAY_16 = (3 << 16) | (1 << 3) | 2
TYPE_CMYK_16 = (6 << 16) | (4 << 3) | 2

SIG_RGB = 0x52474220
SIG_GRAY = 0x47524159
SIG_CMYK = 0x434D594B
SIG_PRINTER = 0x70727472

INTENTS = {"perceptual": 0, "relative": 1, "saturation": 2, "absolute": 3}
FLAG_BPC = 0x2000
FLAG_HIGHRES = 0x0400
FLAG_SOFTPROOF = 0x4000
FLAG_GAMUTCHECK = 0x1000


class Profile:
    def __init__(self, handle, data=None):
        if not handle:
            raise ValueError("Could not open ICC profile")
        self.h = handle
        self._data = data  # keep buffer alive

    @classmethod
    def from_bytes(cls, data):
        return cls(_L.cmsOpenProfileFromMem(data, len(data)), data)

    @classmethod
    def from_file(cls, path):
        with open(path, "rb") as f:
            return cls.from_bytes(f.read())

    @classmethod
    def srgb(cls):
        return cls(_L.cmsCreate_sRGBProfile())

    @property
    def colorspace(self):
        return _L.cmsGetColorSpace(self.h)

    @property
    def device_class(self):
        return _L.cmsGetDeviceClass(self.h)

    @property
    def description(self):
        buf = ctypes.create_string_buffer(512)
        _L.cmsGetProfileInfoASCII(self.h, 0, b"en", b"US", buf, 512)
        return buf.value.decode("latin-1").strip()

    def __del__(self):
        try:
            _L.cmsCloseProfile(self.h)
        except Exception:
            pass


def _fmt_for(profile, channels):
    cs = profile.colorspace
    if cs == SIG_RGB and channels == 3:
        return TYPE_RGB_16
    if cs == SIG_GRAY and channels == 1:
        return TYPE_GRAY_16
    if cs == SIG_CMYK and channels == 4:
        return TYPE_CMYK_16
    raise ValueError("Image has %d channels but its ICC profile colour space does not match" % channels)


def transform(src16, src_profile, dst_profile, intent="relative", bpc=True, proof=None, out8=False,
              paper_white=False, gamut_alarm=None):
    """Convert a uint16 HxWxC array. Returns uint16 HxWx3 (or uint8 if out8).

    If `proof` is given, performs a soft-proof (src -> proof device -> dst).
    paper_white: show the proof absolute colorimetric (paper colour and real black density).
    gamut_alarm: (r, g, b) 16-bit colour painted on pixels the proof device cannot reproduce.
    """
    h, w = src16.shape[:2]
    ch = 1 if src16.ndim == 2 else src16.shape[2]
    src = np.ascontiguousarray(src16.reshape(h, w, ch), dtype=np.uint16)
    flags = FLAG_HIGHRES | (FLAG_BPC if bpc else 0)
    outfmt = TYPE_RGB_8 if out8 else TYPE_RGB_16
    infmt = _fmt_for(src_profile, ch)
    if proof is not None:
        if gamut_alarm:
            codes = (ctypes.c_uint16 * 16)(*gamut_alarm)
            _L.cmsSetAlarmCodes(ctypes.byref(codes))
            flags |= FLAG_GAMUTCHECK
        t = _L.cmsCreateProofingTransform(src_profile.h, infmt, dst_profile.h, outfmt, proof.h,
                                          INTENTS[intent], INTENTS["absolute" if paper_white else "relative"],
                                          flags | FLAG_SOFTPROOF)
    else:
        t = _L.cmsCreateTransform(src_profile.h, infmt, dst_profile.h, outfmt, INTENTS[intent], flags)
    if not t:
        raise RuntimeError("LittleCMS could not build the colour transform")
    out = np.empty((h, w, 3), dtype=np.uint8 if out8 else np.uint16)
    try:
        rows = max(1, 2_000_000 // max(w, 1))
        for y in range(0, h, rows):
            a = src[y:y + rows]
            o = out[y:y + rows]
            _L.cmsDoTransform(t, a.ctypes.data, o.ctypes.data, a.shape[0] * w)
    finally:
        _L.cmsDeleteTransform(t)
    return out
