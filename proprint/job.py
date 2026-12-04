"""Turns UI settings into driver options, a raster, and a CUPS job."""
import glob
import os
import time
import uuid

from . import canon, cups, lcms, render

PROFILE_DIRS = [os.path.expanduser("~/Library/ColorSync/Profiles"), "/Library/ColorSync/Profiles",
                "/Library/Printers/Canon/BJPrinter/Resources/ICCProfiles"]

DEFAULTS = {"media": 51, "quality": 5, "source": "auto", "profile": "auto", "intent": "relative",
            "bpc": True, "fit": "fit", "rotate": "auto", "border_mm": 0.0, "scale_pct": 100.0,
            "copies": 1, "dpi": 600, "profile_id": "auto",
            "zoom_pct": 100.0, "width_mm": 200.0, "offset_x_mm": 0.0, "offset_y_mm": 0.0, "crop": None,
            "align_x": 0.5, "align_y": 0.5, "proof": True, "paper_white": False, "gamut": False}


def printer_profiles():
    """All RGB output (printer) profiles on this Mac."""
    out, seen = [], set()
    for d in PROFILE_DIRS:
        for p in glob.glob(os.path.join(d, "**", "*.ic[cm]"), recursive=True):
            rp = os.path.realpath(p)
            if rp in seen:
                continue
            seen.add(rp)
            try:
                prof = lcms.Profile.from_file(p)
                if prof.device_class != lcms.SIG_PRINTER or prof.colorspace != lcms.SIG_RGB:
                    continue
                out.append({"path": p, "name": prof.description or os.path.basename(p),
                            "canon": "/Library/Printers/Canon" in p})
            except Exception:
                continue
    out.sort(key=lambda x: (x["canon"], x["name"].lower()))
    return out


def resolve(s, ppd):
    """Validate settings. Returns dict with options, header, profile path and messages."""
    s = {**DEFAULTS, **s}
    errors, notes = [], []
    media, quality = int(s["media"]), int(s["quality"])
    if media not in canon.MEDIA:
        errors.append("Unsupported media type")
        return {"errors": errors}
    code, qualities, art = canon.MEDIA[media]
    if quality not in qualities:
        notes.append("%s is not available for this paper on the PRO-10S; using %s." % (
            canon.QUALITY_LABELS.get(quality, quality), canon.QUALITY_LABELS[qualities[0]]))
        quality = qualities[0]
    page = next((p for p in ppd["pages"] if p["name"] == s["page"]), None)
    if not page:
        page, err = cups.custom_page(s["page"], ppd)
        if err:
            errors.append(err)
            return {"errors": errors}
    if not page:
        errors.append("Choose a paper size")
        return {"errors": errors}
    if page.get("custom") and art:
        errors.append("Fine-art, matte-art and canvas media need a 30 mm Art Paper size; the Canon driver has no "
                      "custom size with those margins. Choose a standard Art Paper size.")
    elif not canon.size_allowed(media, page["name"]):
        errors.append("This paper needs a size with 30 mm margins (\"… Art Paper\" sizes). "
                      "The Canon driver stops the job otherwise.")
    source = canon.default_source(media) if s["source"] == "auto" else int(s["source"])
    pid, pentry = canon.pick_profile_id(media, quality, ppd["profiles"])
    if s.get("profile_id") not in (None, "", "auto"):
        pid = int(s["profile_id"])
    # colour profile used for the conversion
    if s["profile"] == "none":
        profile_path = None
        notes.append("No colour management: pixel values are sent to the printer unchanged (for profiling targets).")
    elif s["profile"] == "auto":
        profile_path = pentry["path"] if pentry else None
        if not profile_path:
            errors.append("Canon has no profile for this paper; choose an ICC profile.")
    else:
        profile_path = s["profile"]
        if not os.path.exists(profile_path):
            errors.append("ICC profile not found")
    dpi = int(s["dpi"])
    opts = {
        "PageSize": page["name"],
        "Resolution": "%dx%ddpi" % (dpi, dpi),
        "CNIJMediaType": media,
        "CNIJPrintQuality": quality,
        "CNIJMediaSupply": source,
        "CNIJProfileID": pid,
        # The key part: tell Canon's filter the application already did colour matching,
        # so it must not apply its own colour correction (this is what Print Studio Pro does).
        "AP_ColorMatchingMode": "AP_ApplicationColorMatching",
    }
    return {"errors": errors, "notes": notes, "opts": opts, "page": page, "profile_path": profile_path,
            "quality": quality, "source": source, "profile_id": pid,
            "canon_profile": pentry["file"] if pentry else None, "settings": s}


def render_settings(r):
    s = r["settings"]
    out = {k: s[k] for k in ("fit", "rotate", "border_mm", "scale_pct", "zoom_pct", "width_mm",
                             "offset_x_mm", "offset_y_mm", "crop", "intent", "align_x", "align_y",
                             "proof", "paper_white", "gamut")}
    out.update(profile_path=r["profile_path"], bpc=bool(s["bpc"]))
    return out


def make_print(queue, img, s, ppd, dry_run=False, save_to=None, progress=None):
    """progress(stage, fraction): stages are check, render, write, send."""
    progress = progress or (lambda stage, f: None)
    progress("check", 0)
    r = resolve(s, ppd)
    if r["errors"]:
        raise ValueError(" ".join(r["errors"]))
    hdr = cups.raster_header(queue, r["page"]["name"], int(r["settings"]["dpi"]))
    ok, msg = cups.check_with_driver(queue, hdr, r["opts"])
    if not ok:
        raise ValueError(msg)
    progress("render", 0)
    t0 = time.time()
    page, lay = render.render_page(img, render_settings(r), hdr, lambda f: progress("render", f))
    path = save_to or os.path.join(cups.WORKDIR, "job-%s.ras" % uuid.uuid4().hex[:8])
    progress("write", 0)
    render.write_raster(path, hdr, page, int(r["settings"]["copies"]), lambda f: progress("write", f))
    del page
    result = {"options": r["opts"], "raster": path, "render_seconds": round(time.time() - t0, 1),
              "size_mb": round(os.path.getsize(path) / 1e6), "layout": lay, "driver_check": msg}
    if not dry_run:
        progress("send", 0)
        try:
            result["lp"] = cups.submit(queue, path, r["opts"], img.name)
            result["job_id"] = cups.job_id_from_lp(result["lp"])
        finally:
            if not save_to:
                os.unlink(path)
        result.pop("raster")
    return result
