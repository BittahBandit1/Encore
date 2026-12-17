"""ios_device.py: an iOS port on an iPhone over USB -- for testing a port (TrollStore or a sideload installs it; this runs it)

  ios_device.py setup                      pymobiledevice3 into the iOS toolchain (its own venv), once
  ios_device.py devices                    the iPhones on USB: name, iOS version, id
  ios_device.py start <title>              (re)launch the game
  ios_device.py stop <title>               end it
  ios_device.py log <title> [out]          its session.log (Documents/<title>/session.log; the one before too)
  ios_device.py shot <title> <out.png>     a screenshot (mounts the developer disk image if it must)
  ios_device.py env <title> <file>         the next launch's extra settings: Documents/<title>/launch_env.txt (empty clears)
  ios_device.py files <title>              what the game's Documents/<title> folder holds
  ios_device.py syslog <title> <out> [s]   the phone's system log for s seconds (default 30): the game's lines (its session.log
                                           goes there too, mobile_main.c) and anything else its process says
  ios_device.py serve <title>              a web page on this Mac's network for TrollStore: an Install button for the newest
                                           .tipa in Encore Builds/ios/<title> (TrollStore > Settings: URL scheme on). Stops after 12 h
  ios_device.py unserve <title>            stops it

iOS 17 and later go through Xcode's devicectl where they can; every iOS through pymobiledevice3 (iOS 16 and before have no
CoreDevice, which devicectl needs). The phone: plugged in, "Trust This Computer" answered, Developer Mode on (Settings >
Privacy & Security, iOS 16+) for start, stop and shot.
"""
import json, os, re, subprocess, sys, tempfile

IT = os.environ.get("ATIV_IOS_TOOLCHAIN") or os.path.join(os.path.expanduser("~"), "toolchains", "ativ-ios")
VENV = os.path.join(IT, "pmd3")
PY = os.path.join(VENV, "bin", "python3")


def bundle_id(title): return "io.github.bittahbandit1.encore." + re.sub(r"[^a-z0-9_]", "_", title.lower())


def run(cmd, timeout=300, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        sys.stderr.write((r.stdout or "") + (r.stderr or "")); raise SystemExit(f"failed ({r.returncode}): {' '.join(cmd[:6])}")
    return r


def setup():
    if not os.path.isfile(PY):
        os.makedirs(IT, exist_ok=True)
        run([sys.executable, "-m", "venv", VENV])
    run([PY, "-m", "pip", "install", "--upgrade", "--quiet", "pip"], timeout=900)
    run([PY, "-m", "pip", "install", "--upgrade", "--quiet", "pymobiledevice3"], timeout=1800)
    print(run([PY, "-m", "pymobiledevice3", "version"], check=False).stdout.strip() or "pymobiledevice3 installed")


# the device side runs inside the venv's Python (pymobiledevice3's own API), as a small script per action
HELPER = r'''
import sys, json, os, asyncio, inspect, glob, warnings
warnings.filterwarnings("ignore")
from pymobiledevice3.lockdown import create_using_usbmux
LOOP = asyncio.new_event_loop(); asyncio.set_event_loop(LOOP)
def aw(x): return LOOP.run_until_complete(x) if inspect.isawaitable(x) else x
act, bid, title = sys.argv[1], sys.argv[2], sys.argv[3]
ld = aw(create_using_usbmux())
work = f"/Documents/{title}"
def afc():
    from pymobiledevice3.services.house_arrest import HouseArrestService
    # VendDocuments (the app's Documents, as Finder's file sharing sees it: UIFileSharingEnabled): the whole container
    # (VendContainer) is refused for an app TrollStore installed -- the phone closes the connection
    return aw(HouseArrestService.create(ld, bid, documents_only=True))
def dvt():
    from pymobiledevice3.services.dvt.dvt_secure_socket_proxy import DvtSecureSocketProxyService
    return DvtSecureSocketProxyService(lockdown=ld)
def mount():
    try:
        from pymobiledevice3.services.mobile_image_mounter import auto_mount
        aw(auto_mount(ld))
    except Exception as e: print(f"(developer disk image: {e})")
def crashes(out):
    # the phone's crash reports for the game (its executable is "game"): newest 3, into out.crash<n>.ips
    try:
        from pymobiledevice3.services.crash_reports import CrashReportsManager
        m = aw(CrashReportsManager(ld)) if inspect.isawaitable(CrashReportsManager) else CrashReportsManager(ld)
        d = out + ".crashes"; os.makedirs(d, exist_ok=True)
        aw(m.pull(d, "/", "game"))
        fs = sorted(glob.glob(os.path.join(d, "**", "*"), recursive=True), key=os.path.getmtime)
        fs = [f for f in fs if os.path.isfile(f)]
        print(f"crash reports for the game: {len(fs)}")
        for f in fs[-3:]: print(f"==== {os.path.basename(f)}"); print(open(f, encoding="utf-8", errors="replace").read()[:7000])
    except Exception as e: print(f"crash reports: {type(e).__name__}: {e}")
if act == "devices":
    v = ld.all_values
    print(json.dumps({"name": v.get("DeviceName"), "ios": v.get("ProductVersion"), "model": v.get("ProductType"), "id": v.get("UniqueDeviceID")}))
elif act == "log":
    a = afc()
    for name, out in (("session.log", sys.argv[4]), ("session.prev.log", sys.argv[4] + ".prev")):
        try: data = aw(a.get_file_contents(f"{work}/{name}")); open(out, "wb").write(data); print(f"{name}: {len(data)} bytes -> {out}")
        except Exception as e: print(f"{name}: {type(e).__name__}: {e}")
    crashes(sys.argv[4])
elif act == "env":
    a = afc(); data = open(sys.argv[4], "rb").read()
    try: aw(a.makedirs(work))
    except Exception: pass
    aw(a.set_file_contents(f"{work}/launch_env.txt", data)); print(f"launch_env.txt: {len(data)} bytes")
elif act == "syslog":
    import time
    from pymobiledevice3.services.os_trace import OsTraceService
    secs = float(sys.argv[5]) if len(sys.argv) > 5 else 30.0
    out = open(sys.argv[4], "w", encoding="utf-8"); n = 0; t_end = time.time() + secs
    async def go():
        global n
        svc = OsTraceService(lockdown=ld)
        it = svc.syslog()
        if inspect.isawaitable(it): it = await it
        async def nxt():
            return await it.__anext__() if hasattr(it, "__anext__") else next(it)
        while time.time() < t_end:
            try: e = await asyncio.wait_for(nxt(), timeout=max(0.1, t_end - time.time()))
            except (asyncio.TimeoutError, StopAsyncIteration, StopIteration): break
            proc = os.path.basename(str(getattr(e, "filename", "") or getattr(e, "image_name", "") or ""))
            lab = getattr(e, "label", None); sub = getattr(lab, "subsystem", "") if lab else ""
            if proc == "Encore" or "encore" in str(sub):
                out.write(f"{getattr(e, 'timestamp', '')} {proc} {sub}: {getattr(e, 'message', '')}\n"); out.flush(); n += 1
    LOOP.run_until_complete(go())
    out.close(); print(f"syslog: {n} lines of the game's in {secs:.0f} s -> {sys.argv[4]}")
elif act == "files":
    a = afc()
    for root in ("/Documents", work):
        try: print(root, aw(a.listdir(root)))
        except Exception as e: print(root, type(e).__name__, e)
elif act in ("start", "stop"):
    mount()
    from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl
    from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
    d = dvt(); aw(d.__aenter__()) if hasattr(d, "__aenter__") else d.__enter__()
    pc = ProcessControl(d); aw(getattr(pc, "__aenter__", lambda: None)()) if hasattr(pc, "__aenter__") else None
    if act == "start": print("pid", aw(pc.launch(bundle_id=bid, kill_existing=True)))
    else:
        di = DeviceInfo(d); aw(di.__aenter__()) if hasattr(di, "__aenter__") else None
        n = 0
        for p in aw(di.proclist()):
            if p.get("bundleIdentifier") == bid: aw(pc.kill(p["pid"])); n += 1
        print(f"stopped {n}")
elif act == "shot":
    mount()
    data = None
    try:
        from pymobiledevice3.services.screenshot import ScreenshotService
        s = ScreenshotService(lockdown=ld); data = aw(s.take_screenshot())
    except Exception as e:
        print(f"(screenshotr: {type(e).__name__}: {e})")
        from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
        d = dvt(); aw(d.__aenter__()) if hasattr(d, "__aenter__") else d.__enter__()
        sc = Screenshot(d); aw(sc.__aenter__()) if hasattr(sc, "__aenter__") else None
        data = aw(sc.get_screenshot())
    open(sys.argv[4], "wb").write(data); print(f"screen -> {sys.argv[4]} ({len(data)} bytes)")
'''


def helper(act, title, *extra, timeout=300):
    if not os.path.isfile(PY): raise SystemExit(f"no pymobiledevice3 at {VENV}: run ios_device.py setup")
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f: f.write(HELPER); hp = f.name
    try:
        r = run([PY, hp, act, bundle_id(title), title, *extra], timeout=timeout, check=False)
        sys.stdout.write(r.stdout); sys.stderr.write(r.stderr[-4000:])
        return r.returncode
    finally: os.unlink(hp)


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import port as _port   # (builds_dir: where the builds are, Encore Builds/ios/<title>)
SERVE_PID = os.path.join(tempfile.gettempdir(), "encore-ios-serve.pid")
SERVE_PORT = 8765


def lan_ip():
    for itf in ("en0", "en1"):
        r = subprocess.run(["ipconfig", "getifaddr", itf], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip(): return r.stdout.strip()
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try: s.connect(("192.168.0.1", 9)); return s.getsockname()[0]   # (no packet sent: picks the interface)
    finally: s.close()


def newest_tipa(title):
    d = _port.builds_dir("ios", title)
    fs = [os.path.join(d, f) for f in os.listdir(d) if f.startswith(f"Encore-{title}-") and f.endswith(".tipa")]
    return max(fs, key=os.path.getmtime) if fs else None


def serve_daemon(title, ip):
    """the server itself (detached): / is the install page, /<name>.tipa the newest build, nothing else"""
    import http.server, time, threading
    deadline = time.time() + 12 * 3600

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            t = newest_tipa(title)
            name = os.path.basename(t) if t else ""
            if self.path in ("/", "/index.html"):
                url = f"http://{ip}:{SERVE_PORT}/{name}"
                body = (f"<!doctype html><meta name=viewport content='width=device-width'><title>Encore</title>"
                        f"<body style='font:20px -apple-system;text-align:center;padding:40px'><h2>Encore</h2>"
                        + (f"<p>{name}<br>{os.path.getsize(t) / 1e9:.2f} GB, {time.strftime('%b %d %H:%M', time.localtime(os.path.getmtime(t)))}</p>"
                           f"<p><a style='font-size:28px' href='apple-magnifier://install?url={url}'>Install with TrollStore</a></p>"
                           f"<p style='font-size:14px;color:#888'>TrollStore: Settings, URL scheme enabled. Keep this page bookmarked; it always offers the newest build.</p>"
                           if t else "<p>No build yet.</p>")).encode()
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            if t and self.path == "/" + name:
                self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(os.path.getsize(t))); self.end_headers()
                with open(t, "rb") as f:
                    while True:
                        b = f.read(1 << 20)
                        if not b: break
                        self.wfile.write(b)
                return
            self.send_response(404); self.end_headers()

    srv = http.server.ThreadingHTTPServer(("0.0.0.0", SERVE_PORT), H)
    threading.Thread(target=lambda: (time.sleep(max(0, deadline - time.time())), srv.shutdown()), daemon=True).start()
    srv.serve_forever()
    try: os.unlink(SERVE_PID)
    except OSError: pass


def serving():
    try:
        pid = int(open(SERVE_PID).read().strip()); os.kill(pid, 0); return pid
    except (OSError, ValueError): return 0


def main(argv):
    if not argv: print(__doc__); return 1
    a = argv[0]
    if a == "setup": setup(); return 0
    if a == "_serve": serve_daemon(argv[1], argv[2]); return 0
    if a == "devices":
        r = run(["xcrun", "devicectl", "list", "devices"], check=False, timeout=60)
        print("devicectl:", (r.stdout or r.stderr).strip()[:2000])
        return helper("devices", "-") if os.path.isfile(PY) else 0
    if len(argv) < 2 or not re.fullmatch(r"[A-Z]{4}\d{5}", argv[1]): print(__doc__); return 1
    title = argv[1]
    if a in ("start", "stop", "files"): return helper(a, title)
    if a == "serve":
        ip = lan_ip(); t = newest_tipa(title)
        if not serving():
            p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "_serve", title, ip], start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            open(SERVE_PID, "w").write(str(p.pid))
        print(f"serving on this Mac's network for 12 hours: open http://{ip}:{SERVE_PORT}/ in Safari on the phone (bookmark it)")
        print(f"newest build: {os.path.basename(t) if t else 'none yet'}")
        print("(macOS may ask once whether Python may accept incoming connections: Allow)")
        return 0
    if a == "unserve":
        pid = serving()
        if pid: os.kill(pid, 15); print(f"stopped the install page (pid {pid})")
        else: print("the install page wasn't running")
        try: os.unlink(SERVE_PID)
        except OSError: pass
        return 0
    if a == "syslog":
        if len(argv) < 3: print(__doc__); return 1
        sec = argv[3] if len(argv) > 3 else "30"
        rc = helper("syslog", title, argv[2], sec, timeout=int(float(sec)) + 120)
        if os.path.isfile(argv[2]): print(open(argv[2], encoding="utf-8", errors="replace").read()[-8000:])
        return rc
    if a == "log":
        out = argv[2] if len(argv) > 2 else os.path.join(tempfile.gettempdir(), f"{title}-ios-session.log")
        rc = helper("log", title, out)
        if os.path.isfile(out): print(open(out, encoding="utf-8", errors="replace").read()[-6000:])
        return rc
    if a in ("shot", "env"):
        if len(argv) < 3: print(__doc__); return 1
        return helper(a, title, argv[2], timeout=600)
    print(__doc__); return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
