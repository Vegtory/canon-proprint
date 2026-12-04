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
LOCK = threading.Lock()  # one print/test render at a time
# Previews and thumbnails only read the pixels, so they don't wait for a print render. They have their own lock,
# and a preview that is no longer the newest request is skipped instead of rendered.
PREVIEW_LOCK = threading.Lock()
_PREVIEW_GEN = {"n": 0}
_GEN_LOCK = threading.Lock()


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
            "custom": p.get("custom"),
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
    with _GEN_LOCK:
        _PREVIEW_GEN["n"] += 1
        mine = _PREVIEW_GEN["n"]
    try:
        body, queue, img, ppd = _ctx()
        r = job.resolve(body["settings"], ppd)
        out = {k: r.get(k) for k in ("errors", "notes", "opts", "quality", "source", "profile_id", "canon_profile")}
        out["profile_path"] = r.get("profile_path")
        if r["errors"]:
            return jsonify(out)
        hdr = cups.raster_header(queue, r["page"]["name"], int(r["settings"]["dpi"]))
        if r["page"].get("custom"):
            # The driver's custom-size limits depend on width and length together, so ask it now, not at Print.
            ok, msg = _driver_check(queue, hdr, r["opts"])
            if not ok:
                out["errors"] = [msg]
        if img is None:
            out["geo"] = render.page_geo(job.render_settings(r), r["page"], hdr)
            return jsonify(out)
        with PREVIEW_LOCK:
            if mine != _PREVIEW_GEN["n"]:  # a newer preview is waiting: skip this one
                return jsonify(stale=True)
            jpg, lay, geo = render.preview(img, job.render_settings(r), r["page"], hdr)
        out["jpg"] = base64.b64encode(jpg).decode()
        out["geo"] = geo
        out["layout"] = {k: lay[k] for k in ("print_w_mm", "print_h_mm", "effective_ppi", "cropped", "rot",
                                             "offset_x_mm", "offset_y_mm", "visible")}
        out["layout"]["dpi"] = int(r["settings"]["dpi"])
        return jsonify(out)
    except Exception as e:
        return jsonify(errors=[str(e)]), 400


_CHECKS = {}


def _driver_check(queue, hdr, opts):
    key = (queue, hdr, tuple(sorted((k, str(v)) for k, v in opts.items())))
    if key not in _CHECKS:
        _CHECKS[key] = cups.check_with_driver(queue, hdr, opts)
    return _CHECKS[key]


@app.get("/api/thumb/<iid>")
def thumb(iid):
    img = IMAGES.get(iid)
    if img is None:
        return "not found", 404
    with PREVIEW_LOCK:
        data = render.thumbnail(img)
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "max-age=3600"})


TASKS = {}  # print jobs started from this app: local stages, then the CUPS job id


def _run_task(t, queue, img, settings, ppd, save):
    def progress(stage, frac):
        t["stage"], t["frac"] = stage, round(frac, 3)
    try:
        if LOCK.locked():
            t["stage"] = "wait"
        with LOCK:
            res = job.make_print(queue, img, settings, ppd, dry_run=t["dry_run"], save_to=save, progress=progress)
        res["layout"] = {k: res["layout"][k] for k in ("print_w_mm", "print_h_mm", "effective_ppi")}
        t["result"], t["job_id"] = res, res.get("job_id")
        t["stage"], t["frac"] = ("done" if t["dry_run"] else "cups"), 1
    except Exception as e:
        t["failed_at"] = t["stage"]
        t["stage"], t["error"] = "failed", str(e)
    t["t_local"] = round(time.time() - t["started"], 1)


@app.post("/api/print")
def do_print():
    """Starts the job in the background; follow it with GET /api/task/<id>."""
    try:
        body, queue, img, ppd = _ctx()
        if img is None:
            raise ValueError("Open an image first")
        dry = bool(body.get("dry_run"))
        save = None
        if dry:
            save = os.path.join(os.path.expanduser("~/Desktop"),
                                os.path.splitext(img.name)[0] + "-PRO10S.ras")
        tid = uuid.uuid4().hex[:12]
        t = {"id": tid, "queue": queue, "name": img.name, "dry_run": dry, "stage": "check", "frac": 0,
             "started": time.time(), "copies": int(body["settings"].get("copies", 1)),
             "key": "%s|%s|%s" % (body["settings"].get("page"), body["settings"].get("quality"),
                                  body["settings"].get("dpi"))}
        for old in [k for k, v in TASKS.items() if time.time() - v["started"] > 86400]:
            TASKS.pop(old)
        TASKS[tid] = t
        threading.Thread(target=_run_task, args=(t, queue, img, body["settings"], ppd, save), daemon=True).start()
        return jsonify(task=tid)
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post("/api/maintenance")
def maintenance():
    """Nozzle check / cleaning / deep cleaning, followed like a print with GET /api/task/<id>."""
    body = request.json or {}
    queue, action = body.get("queue"), body.get("action")
    if queue not in [q["name"] for q in queues()]:
        return jsonify(error="Choose a PRO-10S printer"), 400
    if action not in cups.MAINTENANCE:
        return jsonify(error="Unknown maintenance action"), 400
    try:
        jid = cups.send_maintenance(queue, action)
    except Exception as e:
        return jsonify(error=str(e)), 400
    tid = uuid.uuid4().hex[:12]
    TASKS[tid] = {"id": tid, "queue": queue, "name": cups.MAINTENANCE[action][1], "dry_run": False,
                  "kind": "maint", "action": action, "stage": "cups", "frac": 1, "started": time.time(),
                  "copies": 1, "key": "maint|" + action, "job_id": jid}
    return jsonify(task=tid)


def _task_view(t):
    out = {k: v for k, v in t.items()}
    out["elapsed"] = round(time.time() - t["started"], 1)
    if t.get("job_id") and t["stage"] in ("cups", "done", "failed"):
        try:
            js = cups.job_status(t["queue"], t["job_id"])
            out["job"] = js
            if js["state"] in ("completed", "canceled", "aborted"):
                out["stage"] = "done" if js["state"] == "completed" else "failed"
                out["finished"] = True
            if js["state"] in ("pending", "held", "processing", "stopped"):
                out["printer"] = cups.printer_status(t["queue"])
        except Exception as e:
            out["status_error"] = "Could not read the job status from CUPS: %s" % e
    elif t["stage"] in ("done", "failed"):
        out["finished"] = True
    return out


@app.get("/api/task/<tid>")
def task(tid):
    t = TASKS.get(tid)
    if not t:
        return jsonify(error="Unknown print job (ProPrint was restarted?)"), 404
    return jsonify(_task_view(t))


@app.get("/api/tasks/active")
def active_task():
    """The newest unfinished print, so a reloaded window can pick it up again."""
    for t in sorted(TASKS.values(), key=lambda v: -v["started"]):
        if t["dry_run"]:
            continue
        v = _task_view(t)
        return jsonify(v if not v.get("finished") else {})
    return jsonify({})


@app.post("/api/task/<tid>/cancel")
def task_cancel(tid):
    t = TASKS.get(tid)
    if not t or not t.get("job_id"):
        return jsonify(error="This job cannot be cancelled yet: it hasn't reached the print queue."), 400
    try:
        cups.cancel_job(t["queue"], t["job_id"])
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post("/api/printer/<queue>/resume")
def printer_resume(queue):
    if queue not in [q["name"] for q in queues()]:
        return jsonify(error="Unknown printer"), 400
    try:
        cups.resume_queue(queue)
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.get("/api/printer/<queue>")
def printer(queue):
    if queue not in [q["name"] for q in queues()]:
        return jsonify(error="Unknown printer"), 400
    try:
        return jsonify(cups.printer_status(queue))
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
