"""Talking to CUPS and the Canon IJ driver."""
import os
import re
import signal
import struct
import subprocess
import tempfile
import time

from . import lcms

CANON_FILTER = ("/Library/Printers/Canon/BJPrinter/Filters/Raster2CanonIJ/"
                "Raster2CanonIJS.bundle/Contents/MacOS/Raster2CanonIJS")
HEADER_LEN = 4 + 1796
_U = 4 + 256  # start of the integer fields in a v2/v3 header

WORKDIR = os.path.join(tempfile.gettempdir(), "proprint")
os.makedirs(WORKDIR, exist_ok=True)


def _ppd_path(queue):
    return "/etc/cups/ppd/%s.ppd" % queue


def list_queues():
    out = subprocess.run(["lpstat", "-v"], capture_output=True, text=True).stdout
    queues = []
    for line in out.splitlines():
        m = re.match(r"device for (\S+): (.*)", line)
        if not m:
            continue
        name, uri = m.groups()
        try:
            ppd = open(_ppd_path(name), encoding="latin-1").read()
        except OSError:
            continue
        model = re.search(r'^\*ModelName:\s*"([^"]*)"', ppd, re.M)
        model = model.group(1) if model else ""
        if "CNIJMediaType" in ppd and "PRO-10S" in model:
            queues.append({"name": name, "model": model, "uri": uri})
    return queues


def parse_ppd(queue):
    text = open(_ppd_path(queue), encoding="latin-1").read()
    sizes, labels, dims, areas = [], {}, {}, {}
    for m in re.finditer(r'^\*PageSize ([^/:\s]+)(?:/([^:]*))?:', text, re.M):
        sizes.append(m.group(1))
        labels[m.group(1)] = (m.group(2) or m.group(1)).strip()
    for m in re.finditer(r'^\*PaperDimension ([^/:\s]+)[^:]*:\s*"([\d.]+) ([\d.]+)"', text, re.M):
        dims[m.group(1)] = (float(m.group(2)), float(m.group(3)))
    for m in re.finditer(r'^\*ImageableArea ([^/:\s]+)[^:]*:\s*"([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+)"', text, re.M):
        areas[m.group(1)] = tuple(float(m.group(i)) for i in range(2, 6))
    pages = []
    for s in sizes:
        if s not in dims or "Disctray" in s or s.startswith("Custom"):
            continue
        w, h = dims[s]
        pages.append({"name": s, "label": labels[s], "w_pt": w, "h_pt": h,
                      "w_mm": round(w / 72 * 25.4, 1), "h_mm": round(h / 72 * 25.4, 1),
                      "area": areas.get(s)})
    media = {int(m.group(1)): m.group(2).strip() for m in
             re.finditer(r'^\*CNIJMediaType (\d+)/([^:]*):', text, re.M)}
    profiles = []
    for m in re.finditer(r'^\*cupsICCProfile RGB16\.(\d+)\./([^:]*):\s*"([^"]+)"', text, re.M):
        pid, fname, path = int(m.group(1)), m.group(2), m.group(3)
        desc = ""
        try:
            desc = lcms.Profile.from_file(path).description
        except Exception:
            pass
        profiles.append({"id": pid, "file": fname, "path": path, "description": desc})
    res = re.findall(r'^\*Resolution (\d+)x\d+dpi', text, re.M)
    return {"pages": pages, "media": media, "profiles": profiles,
            "resolutions": [int(r) for r in res]}


_tiny_pdf = None
_header_cache = {}


def _tiny():
    global _tiny_pdf
    if not _tiny_pdf:
        from PIL import Image
        _tiny_pdf = os.path.join(WORKDIR, "tiny.pdf")
        Image.new("RGB", (8, 8), (255, 255, 255)).save(_tiny_pdf)
    return _tiny_pdf


def raster_header(queue, page, dpi):
    """Ask the macOS print pipeline itself for the exact raster header of this page size."""
    key = (queue, page, dpi)
    if key in _header_cache:
        return _header_cache[key]
    p = subprocess.Popen(["cupsfilter", "-p", _ppd_path(queue), "-m", "application/vnd.cups-raster",
                          "-o", "PageSize=" + page, "-o", "Resolution=%dx%ddpi" % (dpi, dpi), _tiny()],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    hdr = p.stdout.read(HEADER_LEN)
    p.kill()
    p.wait()
    if len(hdr) != HEADER_LEN or hdr[:4] not in (b"3SaR", b"RaS3"):
        raise RuntimeError("Could not get a raster header from cupsfilter for %s" % page)
    if hdr[:4] != b"3SaR":
        raise RuntimeError("Unexpected big-endian raster header")
    _header_cache[key] = hdr
    return hdr


def header_info(hdr):
    u = struct.unpack_from("<49I", hdr, _U)
    return {"dpi": (u[5], u[6]), "imageable_pt": u[7:11], "page_pt": u[24:26],
            "width": u[29], "height": u[30], "bpc": u[32], "bpp": u[33],
            "bytes_per_line": u[34], "colorspace": u[36], "colors": u[41]}


def _filter_env(queue):
    env = dict(os.environ)
    env.update(PPD=_ppd_path(queue), PRINTER=queue, CONTENT_TYPE="application/vnd.cups-raster",
               FINAL_CONTENT_TYPE="printer/" + queue, CUPS_SERVERROOT="/etc/cups",
               CUPS_DATADIR="/usr/share/cups", CUPS_SERVERBIN="/usr/libexec/cups",
               CHARSET="utf-8", LANG="en_US.UTF-8", TMPDIR=WORKDIR, DEVICE_URI="file:///dev/null")
    return env


def options_string(opts):
    return " ".join("%s=%s" % kv for kv in opts.items())


def check_with_driver(queue, hdr, opts, timeout=6.0):
    """Run Canon's own filter on a tiny raster with these exact settings.

    Returns (ok, message). Catches combinations the driver refuses (it stalls with a
    'com.canon-NNNNNN-warning' state instead of printing)."""
    if not os.path.exists(CANON_FILTER):
        return True, "Canon filter not found locally; skipped driver check"
    info = header_info(hdr)
    h = bytearray(hdr)
    struct.pack_into("<I", h, _U + 30 * 4, 8)
    path = os.path.join(WORKDIR, "check.ras")
    with open(path, "wb") as f:
        f.write(bytes(h) + b"\xff" * (info["bytes_per_line"] * 8))
    errf = open(os.path.join(WORKDIR, "check.log"), "w+b")
    p = subprocess.Popen([CANON_FILTER, "1", "proprint", "check", "1", options_string(opts), path],
                         stdout=subprocess.DEVNULL, stderr=errf, env=_filter_env(queue),
                         start_new_session=True)

    def read_err():
        errf.seek(0)
        return errf.read().decode("latin-1", "replace")

    t0 = time.time()
    while p.poll() is None and time.time() - t0 < timeout:
        time.sleep(0.1)
    if p.poll() is None:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        err = read_err()
        codes = sorted(set(re.findall(r"com\.canon-(\d+)-(\w+)", err)))
        return False, ("The Canon driver refuses this combination (stalls with %s). "
                       "Check paper size / media / source." % ", ".join("%s %s" % c for c in codes) if codes
                       else "The Canon driver did not finish processing a test page.")
    err = read_err()
    if p.returncode != 0:
        errs = [l for l in err.splitlines() if l.startswith("ERROR")]
        return False, "Canon driver error: " + ("; ".join(errs) or "exit %d" % p.returncode)
    return True, "Canon driver accepted the settings"


def submit(queue, raster_path, opts, title):
    args = ["lp", "-d", queue, "-t", title, "-o", "document-format=application/vnd.cups-raster"]
    for k, v in opts.items():
        args += ["-o", "%s=%s" % (k, v)]
    args.append(raster_path)
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("lp failed: " + (r.stderr or r.stdout).strip())
    return r.stdout.strip()
