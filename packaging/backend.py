"""Entry point of the server inside ProPrint.app. The Swift shell starts it and owns its lifetime."""
import os
import sys
import threading

from werkzeug.serving import make_server

from proprint.app import app


def _exit_with_parent():
    # The shell holds the other end of stdin. EOF means it quit or crashed, so never outlive it.
    try:
        while os.read(0, 1024):
            pass
    finally:
        os._exit(0)


if __name__ == "__main__":
    try:
        server = make_server("127.0.0.1", int(os.environ["PROPRINT_PORT"]), app, threaded=True)
    except (OSError, SystemExit) as e:  # werkzeug exits by itself when the port is taken
        print("Could not start the server: %s" % e, file=sys.stderr, flush=True)
        sys.exit(1)
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    print("PROPRINT_READY", flush=True)
    server.serve_forever()
