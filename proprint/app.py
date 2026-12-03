"""Local web UI. Run:  ./proprint.sh   (opens http://127.0.0.1:8765)"""
import base64
import os
import re
import threading
import time
import uuid
import webbrowser

from flask import Flask, Response, jsonify, render_template, request

from . import canon, cups, job, render

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 ** 3
IMAGES = {}
PPD = {}
LOCK = threading.Lock()  # one heavy render at a time


_QUEUES = {"t": 0, "list": []}


def queues():
    """lpstat is slow-ish; the queue list hardly ever changes while the app runs."""
    if time.time() - _QUEUES["t"] > 30:
        _QUEUES["list"], _QUEUES["t"] = cups.list_queues(), time.time()
    return _QUEUES["list"]


def page_variant(name):
    if canon.is_art_size(name):
        return "art"
    return "borderless" if name.endswith(".FullBleed") else "standard"


def page_entry(pg):
    """A PPD page plus which paper it is (by dimensions) and its margin variant."""
    v = page_variant(pg["name"])
    label = re.sub(r"\s*(borderless|Art Paper Margin 30)\s*$", "", pg["label"], flags=re.I).strip()
    return {**{k: x for k, x in pg.items() if k != "area"}, "variant": v, "paper_label": label,
            "paper": "%dx%d" % (round(pg["w_pt"]), round(pg["h_pt"]))}


def ppd_for(queue):
    if queue not in PPD:
        PPD[queue] = cups.parse_ppd(queue)
    return PPD[queue]


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/init")
def init():
    _QUEUES["t"] = 0
    qs = queues()
    data = {"queues": qs, "printers": {}, "profiles": job.printer_profiles(), "defaults": job.DEFAULTS,
            "quality_labels": canon.QUALITY_LABELS, "source_labels": canon.SOURCE_LABELS}
    for q in qs:
        p = ppd_for(q["name"])
        data["printers"][q["name"]] = {
            "pages": [page_entry(pg) for pg in p["pages"]],
            "resolutions": p["resolutions"],
            "media": [{"code": c, "label": p["media"].get(c, str(c)), "qualities": canon.MEDIA[c][1],
                       "art": canon.MEDIA[c][2]} for c in canon.MEDIA_ORDER],
            "profile_ids": [{"id": x["id"], "file": x["file"]} for x in p["profiles"]],
        }
    return jsonify(data)


@app.post("/api/open")
def open_image():
    f = request.files.get("file")
    try:
        if f:
            d = os.path.join(cups.WORKDIR, "uploads")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, uuid.uuid4().hex + "_" + os.path.basename(f.filename or "image"))
            f.save(path)
            try:
                img = render.SourceImage(path, f.filename)
            finally:
                os.unlink(path)  # pixels are in memory now
        else:
            path = os.path.expanduser((request.json or {}).get("path", ""))
            if not os.path.isfile(path):
                return jsonify(error="File not found: " + path), 400
            img = render.SourceImage(path)
    except Exception as e:
        return jsonify(error=str(e)), 400
    iid = uuid.uuid4().hex
    IMAGES.clear()  # keep memory use low: one image at a time
    IMAGES[iid] = img
    w, h = img.size
    return jsonify(id=iid, name=img.name, width=w, height=h, dpi=img.dpi, channels=img.pixels.shape[2],
                   profile=img.profile_name)


def _ctx():
    body = request.json or {}
    queue = body.get("queue")
    if queue not in [q["name"] for q in queues()]:
        raise ValueError("Choose a PRO-10S printer")
    img = IMAGES.get(body.get("image"))
    return body, queue, img, ppd_for(queue)


@app.post("/api/preview")
def preview():
    try:
        body, queue, img, ppd = _ctx()
        r = job.resolve(body["settings"], ppd)
        out = {k: r.get(k) for k in ("errors", "notes", "opts", "quality", "source", "profile_id", "canon_profile")}
        out["profile_path"] = r.get("profile_path")
        if r["errors"]:
            return jsonify(out)
        hdr = cups.raster_header(queue, r["page"]["name"], int(r["settings"]["dpi"]))
        if img is None:
            out["geo"] = render.page_geo(job.render_settings(r), r["page"], hdr)
            return jsonify(out)
        with LOCK:
            jpg, lay, geo = render.preview(img, job.render_settings(r), r["page"], hdr)
        out["jpg"] = base64.b64encode(jpg).decode()
        out["geo"] = geo
        out["layout"] = {k: lay[k] for k in ("print_w_mm", "print_h_mm", "effective_ppi", "cropped", "rot",
                                             "offset_x_mm", "offset_y_mm", "visible")}
        out["layout"]["dpi"] = int(r["settings"]["dpi"])
        return jsonify(out)
    except Exception as e:
        return jsonify(errors=[str(e)]), 400


@app.get("/api/thumb/<iid>")
def thumb(iid):
    img = IMAGES.get(iid)
    if img is None:
        return "not found", 404
    with LOCK:
        data = render.thumbnail(img)
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.post("/api/print")
def do_print():
    try:
        body, queue, img, ppd = _ctx()
        if img is None:
            raise ValueError("Open an image first")
        save = None
        if body.get("dry_run"):
            save = os.path.join(os.path.expanduser("~/Desktop"),
                                os.path.splitext(img.name)[0] + "-PRO10S.ras")
        with LOCK:
            res = job.make_print(queue, img, body["settings"], ppd, dry_run=bool(body.get("dry_run")),
                                 save_to=save)
        res["layout"] = {k: res["layout"][k] for k in ("print_w_mm", "print_h_mm", "effective_ppi")}
        return jsonify(res)
    except Exception as e:
        return jsonify(error=str(e)), 400


def main():
    port = int(os.environ.get("PROPRINT_PORT", "8765"))
    url = "http://127.0.0.1:%d" % port
    import sys
    from urllib.parse import quote
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        url += "/?path=" + quote(os.path.abspath(sys.argv[1]))
    if not os.environ.get("PROPRINT_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print("ProPrint running at", url, "(Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
