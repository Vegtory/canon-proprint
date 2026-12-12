"""Talking to CUPS and the Canon IJ driver."""
import math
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
    custom = None
    if re.search(r'^\*CustomPageSize True', text, re.M):
        w = re.search(r'^\*ParamCustomPageSize Width:\s*\d+\s+points\s+([\d.]+)\s+([\d.]+)', text, re.M)
        h = re.search(r'^\*ParamCustomPageSize Height:\s*\d+\s+points\s+([\d.]+)\s+([\d.]+)', text, re.M)
        if w and h:
            pt = lambda v: float(v) / 72 * 25.4
            # rounded inwards so a size typed at the limit is accepted
            custom = {"min_w_mm": math.ceil(pt(w.group(1)) * 10 - 1e-6) / 10, "max_w_mm": math.floor(pt(w.group(2)) * 10 + 1e-6) / 10,
                      "min_h_mm": math.ceil(pt(h.group(1)) * 10 - 1e-6) / 10, "max_h_mm": math.floor(pt(h.group(2)) * 10 + 1e-6) / 10}
    return {"pages": pages, "media": media, "profiles": profiles,
            "resolutions": [int(r) for r in res], "custom": custom}


CUSTOM_RE = re.compile(r"^Custom\.(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)mm$")


def custom_page_name(w_mm, h_mm):
    return "Custom.%gx%gmm" % (round(float(w_mm), 1), round(float(h_mm), 1))


def custom_page(name, ppd):
    """A 'Custom.WxHmm' page size as a page dict, or (None, error) if it isn't one the PPD allows."""
    m = CUSTOM_RE.match(name or "")
    if not m:
        return None, None
    c = ppd.get("custom")
    if not c:
        return None, "This printer driver does not accept custom paper sizes"
    w, h = float(m.group(1)), float(m.group(2))
    if not (c["min_w_mm"] <= w <= c["max_w_mm"] and c["min_h_mm"] <= h <= c["max_h_mm"]):
        return None, ("Custom paper must be %g–%g mm wide and %g–%g mm long (width runs across the printer, length along the feed)"
                      % (c["min_w_mm"], c["max_w_mm"], c["min_h_mm"], c["max_h_mm"]))
    w_pt, h_pt = w / 25.4 * 72, h / 25.4 * 72
    return {"name": custom_page_name(w, h), "label": "Custom", "w_pt": w_pt, "h_pt": h_pt,
            "w_mm": w, "h_mm": h, "area": None, "custom": True}, None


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
        known = [CANON_CODES[c] + " (Canon code %s)." % c for c, _ in codes if c in CANON_CODES]
        if known:
            return False, "The Canon driver refuses these settings: " + " ".join(known)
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


# ---------------------------------------------------------------- job & printer status (IPP via ipptool)

_STATUS_TEST = """{
  OPERATION Get-Job-Attributes
  GROUP operation-attributes-tag
  ATTR charset attributes-charset utf-8
  ATTR naturalLanguage attributes-natural-language en
  ATTR uri printer-uri $uri
  ATTR integer job-id $job_id
  ATTR name requesting-user-name $user
  ATTR keyword requested-attributes job-state,job-state-reasons,job-state-message,job-printer-state-message,job-printer-state-reasons,job-media-progress,job-media-sheets-completed,job-impressions-completed,time-at-creation,time-at-processing,time-at-completed
}
"""
_PRINTER_TEST = """{
  OPERATION Get-Printer-Attributes
  GROUP operation-attributes-tag
  ATTR charset attributes-charset utf-8
  ATTR naturalLanguage attributes-natural-language en
  ATTR uri printer-uri $uri
  ATTR keyword requested-attributes printer-state,printer-state-reasons,printer-state-message,printer-is-accepting-jobs,queued-job-count,marker-names,marker-levels,marker-low-levels,marker-colors
}
"""
JOB_STATES = {3: "pending", 4: "held", 5: "processing", 6: "stopped", 7: "canceled", 8: "aborted", 9: "completed"}
PRINTER_STATES = {3: "idle", 4: "processing", 5: "stopped"}

# Plain-language text for the IPP state reasons that matter on a photo printer.
REASONS = {
    "media-empty": "Out of paper: load paper in the selected feed slot",
    "media-needed": "Load paper in the selected feed slot",
    "media-jam": "Paper jam: clear it, then press the printer's Resume button",
    "media-low": "Paper is running low",
    "input-tray-missing": "Paper tray missing",
    "marker-supply-empty": "An ink tank is empty: replace it",
    "marker-supply-low": "Ink is running low",
    "marker-waste-almost-full": "The ink absorber is almost full",
    "marker-waste-full": "The ink absorber is full: the printer needs service",
    "toner-empty": "An ink tank is empty: replace it",
    "toner-low": "Ink is running low",
    "cover-open": "A cover is open",
    "door-open": "A cover is open",
    "interlock-open": "A cover is open",
    "output-area-full": "Output tray is full",
    "offline": "The printer is offline: is it switched on and on the network?",
    "shutdown": "The printer is switched off",
    "connecting-to-device": "Connecting to the printer…",
    "timed-out": "The printer did not respond",
    "other": "The printer reports a problem: check its display",
    "cups-missing-filter": "The Canon driver filter is missing",
    "cups-insecure-filter": "The Canon driver filter has unsafe permissions",
    "paused": "The print queue is paused",
}
# Seen on this PRO-10S driver (see canon.py).
CANON_CODES = {
    "008805": "This paper needs a 30 mm Art Paper size",
    "0096": "The printer does not accept this paper size",  # seen for custom sizes past its limits, e.g. 330 x 600 mm
}
_IGNORE = {"none", "cups-waiting-for-job-completed", "processing-to-stop-point", "job-printing",
           "job-incoming", "job-queued", "job-completed-successfully", "cups-remote-pending",
           "cups-remote-pending-held", "cups-remote-processing", "cups-remote-stopped"}


def _ipp(uri, test, **variables):
    import hashlib
    path = os.path.join(WORKDIR, "status-%s.test" % hashlib.md5(test.encode()).hexdigest()[:8])
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(test)
    args = ["ipptool", "-X", "-T", "5"]
    for k, v in {"user": os.environ.get("USER", "proprint"), **variables}.items():
        args += ["-d", "%s=%s" % (k, v)]
    out = subprocess.run(args + [uri, path], capture_output=True, timeout=10).stdout
    end = out.find(b"</plist>")
    if end < 0:
        raise RuntimeError("CUPS did not answer")
    import plistlib
    test_res = plistlib.loads(out[:end + 8])["Tests"][0]
    attrs = {}
    for group in test_res.get("ResponseAttributes", []):
        # ipptool writes valueless attributes (time-at-completed of a running job) as the string "<<no-value>>"
        attrs.update((k, v) for k, v in group.items() if v not in ("<<no-value>>", "<<unknown>>"))
    if test_res.get("StatusCode", "successful-ok") != "successful-ok" and len(attrs) <= 3:
        raise RuntimeError(attrs.get("status-message") or test_res.get("StatusCode"))
    return attrs


def _list(v):
    return v if isinstance(v, list) else [] if v is None else [v]


def explain_reasons(reasons, message=""):
    """IPP state reasons -> [{level, text, code}], most severe first."""
    out, seen = [], set()
    for r in _list(reasons):
        if r in _IGNORE:
            continue
        level = "info"
        base = r
        for suf, lv in (("-error", "error"), ("-warning", "warning"), ("-report", "info")):
            if r.endswith(suf):
                base, level = r[:-len(suf)], lv
                break
        m = re.match(r"com\.canon-(\d+)", base)
        if m:
            text = CANON_CODES.get(m.group(1)) or message or "Canon printer message %s: check the printer" % m.group(1)
            text += "" if m.group(1) in text else " (code %s)" % m.group(1)
        else:
            text = REASONS.get(base) or base.replace("-", " ").capitalize()
        if base in ("offline", "shutdown", "timed-out") and level == "info":
            level = "warning"
        if text not in seen:
            seen.add(text)
            out.append({"level": level, "text": text, "code": r})
    order = {"error": 0, "warning": 1, "info": 2}
    return sorted(out, key=lambda x: order[x["level"]])


def printer_status(queue):
    a = _ipp("ipp://localhost/printers/" + queue, _PRINTER_TEST)
    msg = (a.get("printer-state-message") or "").strip()
    inks = []
    names, levels = _list(a.get("marker-names")), _list(a.get("marker-levels"))
    lows, colors = _list(a.get("marker-low-levels")), _list(a.get("marker-colors"))
    for i, n in enumerate(names):
        inks.append({"name": n, "level": levels[i] if i < len(levels) else -1,
                     "low": lows[i] if i < len(lows) else 10, "color": colors[i] if i < len(colors) else "#888"})
    return {"state": PRINTER_STATES.get(a.get("printer-state"), "unknown"), "message": msg,
            "accepting": bool(a.get("printer-is-accepting-jobs", True)), "queued": a.get("queued-job-count", 0),
            "alerts": explain_reasons(a.get("printer-state-reasons"), msg), "inks": inks}


def job_status(queue, job_id):
    a = _ipp("ipp://localhost/printers/" + queue, _STATUS_TEST, job_id=int(job_id))
    msg = (a.get("job-printer-state-message") or "").strip()
    reasons = _list(a.get("job-state-reasons"))
    st = {"id": int(job_id), "state": JOB_STATES.get(a.get("job-state"), "unknown"), "reasons": reasons,
          "message": msg or (a.get("job-state-message") or "").strip(),
          "alerts": explain_reasons(a.get("job-printer-state-reasons"), msg),
          "media_progress": a.get("job-media-progress") or 0,
          "sheets_done": a.get("job-media-sheets-completed") or 0}
    t0, t1, t2 = (a.get(k) or 0 for k in ("time-at-creation", "time-at-processing", "time-at-completed"))
    st["queued_s"] = max(0, (t1 or time.time()) - t0) if t0 else 0
    st["printing_s"] = max(0, (t2 or time.time()) - t1) if t1 else 0
    if st["state"] in ("aborted", "canceled", "stopped"):
        why = {"job-canceled-by-user": "Cancelled", "job-canceled-at-device": "Cancelled on the printer",
               "aborted-by-system": "CUPS stopped the job", "job-canceled-by-operator": "Cancelled by an administrator",
               "printer-stopped": "The print queue stopped after an error",
               "document-format-error": "The printer could not read the job",
               "job-hold-until-specified": "Job is on hold"}
        st["why"] = next((why[r] for r in reasons if r in why), "")
    return st


def job_id_from_lp(out):
    m = re.search(r"request id is \S+-(\d+)", out)
    return int(m.group(1)) if m else None


def cancel_job(queue, job_id):
    r = subprocess.run(["cancel", "%s-%d" % (queue, int(job_id))], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or "cancel failed")


def resume_queue(queue):
    r = subprocess.run(["cupsenable", queue], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or "cupsenable failed")
    subprocess.run(["cupsaccept", queue], capture_output=True)


# ---------------------------------------------------------------- maintenance (Canon's own CUPS commands)
# Measured with Canon's Command2CanonIJ filter (run offline, output to a file): each command turns into
# one BJL instruction for the printer. Only these are exposed; the filter also knows heavier ones
# (CIJUtilitySystemCleaning = @CLEANING=4ALL) that ProPrint deliberately leaves out.
MAINTENANCE = {
    "nozzle": ("CIJUtilityNozzleCheck", "Nozzle check"),      # @TESTPRINT=NOZZLECHECK
    "clean": ("CIJUtilityCleaning", "Print head cleaning"),    # @CLEANING=1ALL
    "deep": ("CIJUtilityDeepCleaning", "Deep cleaning"),       # @CLEANING=2ALL
}


def send_maintenance(queue, action):
    """Queue a Canon maintenance command like the Canon IJ Printer Utility does. Returns the CUPS job id."""
    cmd, title = MAINTENANCE[action]
    path = os.path.join(WORKDIR, "cmd-%s.txt" % action)
    with open(path, "w") as f:
        f.write("#CUPS-COMMAND\n%s\n" % cmd)
    r = subprocess.run(["lp", "-d", queue, "-t", title, "-o", "document-format=application/vnd.cups-command", path],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("lp failed: " + (r.stderr or r.stdout).strip())
    return job_id_from_lp(r.stdout)
