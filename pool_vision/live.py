"""Read-only Pi snapshot monitor. No control endpoints, no EV3 connection."""
import argparse
import base64
import csv
from datetime import datetime
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlsplit
import webbrowser
from engine import Vision, DEFAULT
from replay import APP, ROOT, WEIGHTS, FIELDS, logrow

MAX_AGE = 1.0
display = (0, {"error":"Waiting for the first fresh image."})


def read_pi(url):
    start = monotonic()
    conn = (HTTPSConnection if url.scheme=="https" else HTTPConnection)(url.hostname, url.port, timeout=2)
    try:
        conn.request("GET","/api/health")
        r = conn.getresponse()
        if r.status != 200:
            raise ValueError("Health endpoint returned HTTP "+str(r.status))
        status = json.loads(r.read(524288))
        age = float(status["frame_age_s"])
        if (status["camera"]["ready"] is not True or status["camera"].get("error")
                or not 0 <= age < MAX_AGE):
            raise ValueError("Camera not ready or stale")
        conn.request("GET","/api/snapshot")
        r = conn.getresponse()
        if r.status != 200 or r.getheader("Content-Type","").split(";")[0] != "image/jpeg":
            raise ValueError("Missing JPEG snapshot")
        jpeg = r.read(2000001)
        if not jpeg or len(jpeg)>2000000 or monotonic()-start+age>=MAX_AGE:
            raise ValueError("Delayed or invalid JPEG")
        # Health and image are separate requests. This is a conservative age
        # estimate for the display, not a sensor capture timestamp.
        return jpeg, start-age
    finally:
        conn.close()


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != "127.0.0.1:"+str(self.server.server_port):
            self.send_error(403)
            return
        if self.path=="/":
            content,mime=(APP/"dashboard.html").read_bytes(),"text/html"
        elif self.path=="/review.js":
            content,mime=b"window.monitor=true;","text/javascript"
        elif self.path=="/status":
            stamp, data = display
            if "src" in data and monotonic()-stamp >= MAX_AGE:
                data={"error":"The last observation has expired."}
            content,mime=json.dumps(data,allow_nan=False).encode(),"application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(content)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Frame-Options","DENY")
        self.end_headers()
        self.wfile.write(content)

    def log_message(self,*args):
        pass


def observe(engine, url, stop, log):
    global display
    previous, last, n = None, 0, 0
    writer = csv.DictWriter(log,fieldnames=["time","status"]+FIELDS,extrasaction="ignore")
    writer.writeheader()
    while not stop.is_set():
        start = monotonic()
        try:
            jpeg, stamp = read_pi(url)
            if jpeg == previous:
                raise ValueError("Repeated snapshot; waiting for a change")
            if start-last>=MAX_AGE:
                engine.reset()
            previous = jpeg
            data = engine.analyse(jpeg)
            if monotonic()-stamp>=MAX_AGE:
                raise ValueError("Result expired during processing")
            last=start
            n+=1
            data.update(src="data:image/jpeg;base64,"+base64.b64encode(jpeg).decode(),frame=n,clip=0)
            display=(stamp,data)
            row=dict(logrow(data),status="ok")
        except Exception as exc:
            engine.reset()
            message=str(exc)[:140] or type(exc).__name__
            display=(0,{"error":message})
            row={"status":"unavailable: "+message}
        row["time"]=datetime.now().astimezone().isoformat(timespec="milliseconds")
        writer.writerow(row)
        log.flush()
        stop.wait(max(0,(1/3 if row["status"]=="ok" else 1)-(monotonic()-start)))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pi",required=True,help="Existing boat dashboard base URL, including port")
    p.add_argument("--trash",type=Path,default=WEIGHTS/"trash_detector.pt")
    p.add_argument("--water",type=Path,default=WEIGHTS/"water_best.onnx")
    p.add_argument("--cpu",action="store_true")
    p.add_argument("--profile",type=Path,default=DEFAULT)
    args=p.parse_args()
    url=urlsplit(args.pi)
    if (url.scheme not in ("http","https") or not url.hostname or url.username is not None
            or url.path not in ("","/") or url.query or url.fragment):
        p.error("Supply your boat dashboard base URL only.")
    engine=Vision(args.water,args.trash,args.cpu,args.profile)
    out=ROOT/"runs"/datetime.now().strftime("camera_%Y%m%d_%H%M%S_%f")
    out.mkdir(parents=True)
    stop=Event()
    with ThreadingHTTPServer(("127.0.0.1",8777),Dashboard) as server, (out/"camera.csv").open(
            "x",encoding="utf-8",newline="") as log:
        thread=Thread(target=observe,args=(engine,url,stop,log),daemon=True)
        thread.start()
        print("Read-only preview: http://127.0.0.1:8777/ | Ctrl+C to exit |",out, flush=True)
        try:
            webbrowser.open("http://127.0.0.1:8777/")
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            thread.join()


if __name__=="__main__":
    main()
