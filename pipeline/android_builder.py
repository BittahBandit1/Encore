"""android_builder.py: the Android builder app -- Encore for Android with no game inside. It carries the tools (Python with the
pipeline, Clang and LLD built for Android by Termux, the NDK's sysroot, SDL3, FFmpeg) and builds the player's games on the
phone itself (runtime/platform/android/builder/README.md).

  android_builder.py toolchain        what the APK is made from: the Android toolchain (setup-toolchain.sh), Termux's
                                      packages (pinned in termux-packages.json), Python's two native modules built for Android
  android_builder.py build            the APK: <Encore Builds>/android-builder/Encore-Builder-<version>.apk
  android_builder.py install|uninstall|start|stop     on the device (adb; the Moto first when several are there)
  android_builder.py auto             start it and build everything in Documents/Encore/Import (a test's way in)
  android_builder.py push_inputs      this Mac's firmware file (~/Downloads/PSVUPDAT.PUP) and the library's copy of each
                                      game into the device's Documents/Encore/Import (adb push --sync: what changed)
  android_builder.py log <out>        the builder's log, the newest game session.log and logcat's last lines
  android_builder.py shot <out.png>   the screen
  android_builder.py files <out>      what's in Import, the app's library, free space
  android_builder.py clear            the app's data wiped (its library and tools: a first start again)
  android_builder.py tap <x> <y> | key <KEYCODE_...> | back

Everything is made on the disk the repository is on (Encore Builds/android-builder: downloads and work too), not the
internal one. Nothing of any game goes into the APK.
"""
import concurrent.futures
import glob
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import time
import zipfile

R = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(R); sys.path.insert(0, R)
from datadir import library_dir  # noqa: E402

PKG = "io.github.bittahbandit1.encore.builder"
API = 29
AT = os.environ.get("ATIV_ANDROID_TOOLCHAIN") or os.path.join(os.path.expanduser("~"), "toolchains", "ativ-android")
ADB = os.path.join(AT, "platform-tools", "adb")
OUTD = os.path.join(os.environ.get("ENCORE_BUILDS") or os.path.join(os.path.dirname(ROOT), "Encore Builds"), "android-builder")
# the work (Termux's packages unpacked, the staged tools: tens of thousands of small files) in a disk image beside the APK:
# the builds disk may be exFAT, slow with small files and without links; the image is APFS, and on the same disk
WORK_IMAGE = os.path.join(OUTD, "work.sparsebundle")
WORK = "/Volumes/EncoreBuilderWork" if sys.platform == "darwin" else os.path.join(OUTD, "work")   # (the image mounted)
HERE = os.path.join(ROOT, "runtime", "platform", "android", "builder")
LOCK = os.path.join(HERE, "termux-packages.json")
TERMUX = "https://packages.termux.dev/apt/termux-main/"
ROOTS = ["clang", "lld", "python"]   # (what the phone runs; their dependencies from the package index)
SKIP = {"termux-tools", "termux-exec", "termux-keyring", "termux-licenses", "coreutils", "dash", "bash", "procps", "dpkg", "apt",
        "python-pip", "python-ensurepip-wheels", "ndk-sysroot", "make", "binutils", "binutils-bin", "libllvm-static", "lldb",
        "clang-tools", "resolv-conf", "ca-certificates", "pkg-config", "libcompiler-rt",
        "readline", "gdbm"}   # (GPL 3, and nothing the pipeline uses: Python's readline and dbm.gnu modules are left out with them)
PYCRYPTODOME, CAPSTONE = "3.24.0", "5.0.9"   # (requirements.txt's)
SYSTEM_LIBS = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libandroid.so", "libz.so", "libEGL.so", "libGLESv2.so", "libvulkan.so",
               "libOpenSLES.so", "libaaudio.so", "libmediandk.so", "libjnigraphics.so", "libstdc++.so"}


def say(s): print(s, flush=True)
def die(s): say(f"android_builder: {s}"); sys.exit(1)


def run(argv, **kw):
    kw.setdefault("check", True)
    return subprocess.run([str(a) for a in argv], **kw)


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def ndk_bin():
    b = sorted(glob.glob(os.path.join(glob.escape(AT), "ndk", "toolchains", "llvm", "prebuilt", "*", "bin")))
    if not b: die(f"no NDK in {AT}: run runtime/platform/android/setup-toolchain.sh")
    return b[0]


# ---- Termux's packages, pinned

def fetch(url, dst, want=None):
    if os.path.isfile(dst) and (want is None or sha256(dst) == want): return dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    run(["curl", "-fsSL", "--retry", "3", "-o", dst + ".part", url])
    if want and sha256(dst + ".part") != want: os.remove(dst + ".part"); die(f"checksum mismatch: {url}")
    os.replace(dst + ".part", dst)
    return dst


def termux_index():
    p = fetch(TERMUX + "dists/stable/main/binary-aarch64/Packages", os.path.join(WORK, "dl", f"Packages-{int(time.time() // 86400)}"))
    pk = {}
    for stanza in open(p, encoding="utf-8").read().split("\n\n"):
        f = {}
        for line in stanza.splitlines():
            if ":" in line and not line.startswith(" "):
                k, v = line.split(":", 1); f[k] = v.strip()
        if "Package" in f: pk[f["Package"]] = f
    return pk


def lock():
    """the packages the APK carries: termux-packages.json when it's there (pinned), else resolved from Termux's index now and
    written there (commit it: the next build is the same)"""
    if os.path.isfile(LOCK): return json.load(open(LOCK))
    idx = termux_index(); want, todo = {}, list(ROOTS)
    while todo:
        n = todo.pop()
        if n in want or n in SKIP: continue
        if n not in idx: say(f"  (no package {n} in Termux's index: skipped)"); continue
        f = idx[n]; want[n] = {k: f[k] for k in ("Package", "Version", "Filename", "SHA256") if k in f}
        for dep in (f.get("Depends") or "").split(","):
            d = dep.split("|")[0].strip().split(" ")[0]
            if d: todo.append(d)
    data = {"base_url": TERMUX, "note": "android_builder.py: Termux's packages the builder APK carries (delete this file to take newer ones)",
            "packages": [want[k] for k in sorted(want)]}
    with open(LOCK, "w") as f: json.dump(data, f, indent=1); f.write("\n")
    say(f"pinned {len(want)} Termux packages in {os.path.relpath(LOCK, ROOT)}")
    return data


KEEP = re.compile(r"^data/data/com\.termux/files/usr/(bin/|lib/(?!.*\.a$)(?!cmake/)(?!pkgconfig/)|include/python3|share/doc/|share/LICENSES/)")


def extract_deb(path, dst):
    """a .deb's files into dst: the programs, libraries, Python's headers and the licences (not the rest of include/ and
    share/: manuals, terminfo, LLVM's own headers)"""
    raw = open(path, "rb").read()
    if raw[:8] != b"!<arch>\n": die(f"not a .deb: {path}")
    i = 8
    while i + 60 <= len(raw):
        h = raw[i:i + 60]; name = h[:16].decode().strip().rstrip("/"); size = int(h[48:58]); i += 60
        if name.startswith("data.tar"):
            with tarfile.open(fileobj=io.BytesIO(raw[i:i + size])) as t:
                ms = [m for m in t if KEEP.match(os.path.normpath(m.name.lstrip("./")) + ("/" if m.isdir() else ""))]
                t.extractall(dst, members=ms, filter="tar")
            return
        i += size + (size & 1)
    die(f"no data in {path}")


def termux_tree():
    """the pinned packages unpacked once: their usr/ (data/data/com.termux/files/usr)"""
    lk = lock(); stamp = hashlib.sha256(json.dumps(lk, sort_keys=True).encode()).hexdigest()
    top = os.path.join(WORK, "termux"); usr = os.path.join(top, "data", "data", "com.termux", "files", "usr")
    if os.path.isfile(os.path.join(top, ".stamp")) and open(os.path.join(top, ".stamp")).read() == stamp: return usr
    debs = os.path.join(WORK, "dl", "debs")
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        paths = list(ex.map(lambda p: fetch(lk["base_url"] + p["Filename"], os.path.join(debs, os.path.basename(p["Filename"])), p["SHA256"]), lk["packages"]))
    shutil.rmtree(top, ignore_errors=True); os.makedirs(top)
    for p in paths: extract_deb(p, top)
    with open(os.path.join(top, ".stamp"), "w") as f: f.write(stamp)
    say(f"Termux packages: {len(paths)} unpacked")
    return usr


# ---- ELF: a Termux program or library made to load from the APK's library folder

def dyn_strings(data):
    """(tag, offset in the file, string) for DT_NEEDED, DT_SONAME, DT_RPATH and DT_RUNPATH"""
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1: raise ValueError("not a little-endian 64-bit ELF")
    phoff = struct.unpack_from("<Q", data, 32)[0]; phent, phnum = struct.unpack_from("<HH", data, 54)
    loads, dyn = [], None
    for i in range(phnum):
        kind, _fl, off, va, _pa, fsz, _msz, _al = struct.unpack_from("<IIQQQQQQ", data, phoff + i * phent)
        if kind == 1: loads.append((va, off, fsz))
        elif kind == 2: dyn = (off, fsz)
    if not dyn: return []
    ents, strtab = [], None
    for c in range(dyn[0], dyn[0] + dyn[1], 16):
        tag, val = struct.unpack_from("<qQ", data, c)
        if tag == 0: break
        ents.append((tag, val))
        if tag == 5: strtab = val
    base = next(off + strtab - va for va, off, sz in loads if va <= strtab < va + sz)
    out = []
    for tag, val in ents:
        if tag in (1, 14, 15, 29):
            s = base + val; e = data.index(0, s); out.append((tag, s, data[s:e].decode()))
    return out


def relocated(data):
    """the ELF with its run paths pointed at its own folder and versioned library names (libfoo.so.3) made plain (libfoo.so:
    the APK holds only lib*.so); and the libraries it needs, by their new names"""
    data = bytearray(data); needs = []
    for tag, at, s in dyn_strings(data):
        new = "$ORIGIN" if tag in (15, 29) else re.sub(r"\.so(\.[0-9]+)+$", ".so", s)
        if tag == 1: needs.append((s, new))
        if len(new) > len(s): raise ValueError(f"can't rename {s} to {new} in place")
        data[at:at + len(s)] = new.encode() + b"\0" * (len(s) - len(new))
    return bytes(data), needs


def bundle(usr, programs, dst):
    """programs ((source, name in the APK)) and every library they need, relocated, into dst; the libraries that weren't there"""
    os.makedirs(dst, exist_ok=True); queue = list(programs); done = set(); missing = set()
    while queue:
        src, name = queue.pop()
        if name in done: continue
        data, needs = relocated(open(os.path.realpath(src), "rb").read())
        with open(os.path.join(dst, name), "wb") as f: f.write(data)
        done.add(name)
        for orig, new in needs:
            if new in SYSTEM_LIBS or new in done: continue
            cand = [os.path.join(usr, "lib", orig), os.path.join(usr, "lib", new)]
            hit = next((c for c in cand if os.path.exists(c)), None)
            if hit: queue.append((hit, new))
            else: missing.add(orig)
    return done, missing


# ---- Python's two native helpers, built for Android (pycryptodome's AES, capstone's disassembler)

def pip_sdist(name, ver):
    """a package's source from PyPI (its .tar.gz, checked against the SHA-256 PyPI lists), unpacked once"""
    d = os.path.join(WORK, "dl", "sdist"); os.makedirs(d, exist_ok=True)
    meta = os.path.join(d, f"{name}-{ver}.json")
    fetch(f"https://pypi.org/pypi/{name}/{ver}/json", meta)
    sd = next((u for u in json.load(open(meta))["urls"] if u["packagetype"] == "sdist"), None)
    if not sd: die(f"PyPI has no source package for {name} {ver}")
    tgz = fetch(sd["url"], os.path.join(d, sd["filename"]), sd["digests"]["sha256"])
    src = os.path.join(WORK, "src", f"{name}-{ver}")
    if not os.path.isdir(src):
        os.makedirs(os.path.dirname(src), exist_ok=True)
        with tarfile.open(tgz) as t:
            top = t.getnames()[0].split("/")[0]
            t.extractall(os.path.dirname(src), filter="data")
        if top != os.path.basename(src): os.rename(os.path.join(os.path.dirname(src), top), src)
    return src


def setup_extensions(src):
    """the Extension(...) calls in a setup.py, read without running it: (name, sources, include_dirs, define_macros)"""
    import ast
    out = []
    for node in ast.walk(ast.parse(open(os.path.join(src, "setup.py")).read())):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "Extension":
            try:
                args = [ast.literal_eval(a) for a in node.args]
                kw = {k.arg: ast.literal_eval(k.value) for k in node.keywords if k.arg}
            except ValueError:
                continue
            name = args[0] if args else kw.get("name")
            srcs = args[1] if len(args) > 1 else kw.get("sources", [])
            if isinstance(name, str): out.append((name, srcs, kw.get("include_dirs", []), kw.get("define_macros", [])))
    return out


def build_pycryptodome(site, pyinc):
    src = pip_sdist("pycryptodome", PYCRYPTODOME)
    shutil.copytree(os.path.join(src, "lib", "Crypto"), os.path.join(site, "Crypto"), dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("SelfTest", "*.pyi", "__pycache__"))
    exts = setup_extensions(src)
    if not exts: die("pycryptodome: no extensions found in its setup.py")
    cc = os.path.join(ndk_bin(), f"aarch64-linux-android{API}-clang")
    defs = ["-DHAVE_STDINT_H", "-DHAVE_POSIX_MEMALIGN", "-DHAVE_UINT128", "-DSYS_BITS=64", "-DLITTLE_ENDIAN"]
    built = skipped = 0
    for name, srcs, incs, macros in exts:
        if not name.startswith("Crypto."): continue
        out = os.path.join(site, *name.split(".")) + ".so"
        inc = [f"-I{os.path.join(src, d)}" for d in incs] + [f"-I{os.path.join(src, 'src')}", f"-I{pyinc}"]
        mac = [f"-D{k}" + (f"={v}" if v is not None else "") for k, v in macros]
        r = subprocess.run([cc, "-shared", "-fPIC", "-O2", "-w", "-Wl,-z,max-page-size=16384"] + defs + mac + inc +
                           [os.path.join(src, x) for x in srcs] + ["-o", out], capture_output=True, text=True)
        if r.returncode:
            skipped += 1
            say(f"  pycryptodome: {name} left out (x86-only or not needed): {(r.stderr.strip().splitlines() or [''])[-1][:120]}")
        else: built += 1
    say(f"pycryptodome {PYCRYPTODOME}: {built} native parts built for Android ({skipped} left out)")


def build_capstone(site):
    src = pip_sdist("capstone", CAPSTONE)
    core = next((d for d in (os.path.join(src, "src"), os.path.join(src, "capstone")) if os.path.isfile(os.path.join(d, "CMakeLists.txt"))), None)
    if not core: die("capstone: no C sources in its source package")
    bd = os.path.join(WORK, "capstone-build"); shutil.rmtree(bd, ignore_errors=True)
    tc = os.path.join(AT, "ndk", "build", "cmake", "android.toolchain.cmake")
    gen = ["-G", "Ninja"] if shutil.which("ninja") else []
    run(["cmake", "-S", core, "-B", bd] + gen + [f"-DCMAKE_TOOLCHAIN_FILE={tc}", "-DANDROID_ABI=arm64-v8a", f"-DANDROID_PLATFORM=android-{API}",
         "-DCMAKE_BUILD_TYPE=Release", "-DCAPSTONE_BUILD_SHARED=ON", "-DBUILD_SHARED_LIBS=ON", "-DCAPSTONE_BUILD_STATIC=OFF",
         "-DCAPSTONE_BUILD_TESTS=OFF", "-DCAPSTONE_BUILD_CSTOOL=OFF", "-DCAPSTONE_ARCHITECTURE_DEFAULT=OFF", "-DCAPSTONE_ARM_SUPPORT=ON",
         "-DCAPSTONE_ARM64_SUPPORT=ON", "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,-z,max-page-size=16384"], capture_output=True)
    run(["cmake", "--build", bd, "-j8"], capture_output=True)
    lib = next((p for p in sorted(glob.glob(os.path.join(glob.escape(bd), "libcapstone.so*"))) if not os.path.islink(p)), None)
    if not lib: die("capstone: no libcapstone.so built")
    pkg = os.path.join(src, "capstone") if os.path.isfile(os.path.join(src, "capstone", "__init__.py")) else None
    if not pkg: die("capstone: no Python package in its source")
    shutil.copytree(pkg, os.path.join(site, "capstone"), dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.so*", "*.dylib", "src", "include"))
    os.makedirs(os.path.join(site, "capstone", "lib"), exist_ok=True)
    data, _ = relocated(open(lib, "rb").read())
    with open(os.path.join(site, "capstone", "lib", "libcapstone.so"), "wb") as f: f.write(data)
    say(f"capstone {CAPSTONE}: libcapstone.so built for Android (ARM, ARM64)")


# ---- the APK

def mount_work():
    if os.path.ismount(WORK): return
    os.makedirs(OUTD, exist_ok=True)
    if sys.platform != "darwin": os.makedirs(WORK, exist_ok=True); return   # (Linux: its own filesystem is fine)
    if not os.path.isdir(WORK_IMAGE):
        run(["hdiutil", "create", "-quiet", "-size", "12g", "-type", "SPARSEBUNDLE", "-fs", "APFS", "-volname", "EncoreBuilderWork", WORK_IMAGE])
    r = subprocess.run(["hdiutil", "attach", "-nobrowse", WORK_IMAGE], capture_output=True, text=True)
    if r.returncode or not os.path.ismount(WORK): die(f"can't mount {WORK_IMAGE}: {r.stdout.strip()} {r.stderr.strip()}")


def unmount_work():
    if sys.platform == "darwin" and os.path.ismount(WORK):
        subprocess.run(["hdiutil", "detach", "-quiet", WORK])


def toolchain():
    if not os.path.isfile(os.path.join(AT, "SDL3", "lib", "libSDL3.so")) or not os.path.isfile(ADB):
        run(["/bin/bash", os.path.join(ROOT, "runtime", "platform", "android", "setup-toolchain.sh")])
    mount_work()
    return termux_tree()


def version():
    """the builder's version (runtime/platform/android/builder/VERSION, as v<it>) and this machine's build number"""
    v = "v" + open(os.path.join(HERE, "VERSION")).read().strip()
    n_file = os.path.join(OUTD, "build-number"); n = int(open(n_file).read()) + 1 if os.path.isfile(n_file) else 1
    with open(n_file, "w") as f: f.write(str(n))
    return v, n


def build():
    usr = toolchain()
    stage = os.path.join(WORK, "stage"); shutil.rmtree(stage, ignore_errors=True)
    tools, native = os.path.join(stage, "tools"), os.path.join(stage, "lib")
    # programs and their libraries (the APK's library folder: the only place a program may start from)
    clang = next(p for p in sorted(glob.glob(os.path.join(glob.escape(usr), "bin", "clang-[0-9]*"))) if not os.path.islink(p))
    lld = os.path.join(usr, "bin", "lld")
    pyexe = next(p for p in sorted(glob.glob(os.path.join(glob.escape(usr), "bin", "python3.[0-9]*"))) if re.search(r"python3\.\d+$", p) and not os.path.islink(p))
    pyver = os.path.basename(pyexe)[len("python"):]
    done, missing = bundle(usr, [(clang, "libencore-clang.so"), (lld, "libencore-lld.so"), (pyexe, "libencore-python.so")], native)
    if missing: die(f"libraries the programs need that no package had: {', '.join(sorted(missing))}")
    # Python: the standard library, its native modules (their libraries into the APK's folder too), and the two packages
    pylib = os.path.join(usr, "lib", f"python{pyver}"); dpy = os.path.join(tools, "python", "lib", f"python{pyver}")
    shutil.copytree(pylib, dpy, symlinks=False, ignore=shutil.ignore_patterns(
        "test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "pydoc_data", "site-packages", "__pycache__",
        "config-*", "*.pyc", "_tkinter*"))
    dyn = os.path.join(dpy, "lib-dynload"); dropped = []
    for so in sorted(glob.glob(os.path.join(glob.escape(dyn), "*.so"))):
        data, needs = relocated(open(so, "rb").read())
        libs = [(os.path.join(usr, "lib", o), n) for o, n in needs if n not in SYSTEM_LIBS and n not in done]
        if any(not os.path.exists(p) and not os.path.exists(os.path.join(usr, "lib", n)) for p, n in libs):
            os.remove(so); dropped.append(os.path.basename(so)); continue
        with open(so, "wb") as f: f.write(data)
        more, _m = bundle(usr, [(p if os.path.exists(p) else os.path.join(usr, "lib", n), n) for p, n in libs], native); done |= more
    if dropped: say(f"  Python modules left out (a library no package had): {', '.join(dropped)}")
    site = os.path.join(dpy, "site-packages"); os.makedirs(site)
    build_pycryptodome(site, os.path.join(usr, "include", f"python{pyver}"))
    build_capstone(site)
    # the compiler's side: the NDK's sysroot (headers, Android's libraries for API 29, libc++), Clang's own headers and the
    # NDK's runtime libraries (builtins, libunwind) as its resource folder
    nb = ndk_bin(); sysroot = os.path.join(os.path.dirname(nb), "sysroot")
    shutil.copytree(os.path.join(sysroot, "usr", "include"), os.path.join(tools, "sysroot", "usr", "include"))
    sl = os.path.join(sysroot, "usr", "lib", "aarch64-linux-android"); dl_ = os.path.join(tools, "sysroot", "usr", "lib", "aarch64-linux-android")
    os.makedirs(dl_)
    for f in os.listdir(sl):
        p = os.path.join(sl, f)
        if os.path.isfile(p) and f.endswith((".a", ".o")): shutil.copy2(p, dl_)
    shutil.copytree(os.path.join(sl, str(API)), os.path.join(dl_, str(API)))
    cres = sorted(glob.glob(os.path.join(glob.escape(usr), "lib", "clang", "*", "include")))[-1]
    shutil.copytree(cres, os.path.join(tools, "clang", "include"))
    nres = sorted(glob.glob(os.path.join(glob.escape(os.path.dirname(nb)), "lib", "clang", "*", "lib", "linux")))[-1]
    os.makedirs(os.path.join(tools, "clang", "lib"))
    shutil.copytree(nres, os.path.join(tools, "clang", "lib", "linux"), ignore=lambda d, fs: [f for f in fs if any(a in f for a in ("x86", "i686", "arm-", "riscv", "i386"))])
    # SDL3 and FFmpeg as the Mac's Android toolchain has them (runtime/build.py's ATIV_ANDROID_TOOLCHAIN layout)
    for d in ("SDL3/include", "ffmpeg/include", "ffmpeg/lib"):
        shutil.copytree(os.path.join(AT, d), os.path.join(tools, "android", d), ignore=shutil.ignore_patterns("pkgconfig", "cmake"))
    os.makedirs(os.path.join(tools, "android", "SDL3", "lib"))
    shutil.copy2(os.path.join(AT, "SDL3", "lib", "libSDL3.so"), os.path.join(tools, "android", "SDL3", "lib"))
    # Encore's tools (vitarecomp dist: what an install carries)
    e = dict(os.environ, NATIV_DIST_BUILT="0", NATIV_RELEASES=os.environ.get("NATIV_RELEASES", "BittahBandit1/encore"))
    run([sys.executable, os.path.join(R, "vitarecomp.py"), "dist", os.path.join(tools, "encore")], env=e)
    # licences
    lic = os.path.join(tools, "licenses"); os.makedirs(lic)
    shutil.copytree(os.path.join(usr, "share", "doc"), os.path.join(lic, "termux-packages"), dirs_exist_ok=True, ignore_dangling_symlinks=True)
    for n in ("NOTICE", "NOTICE.toolchain"):
        p = os.path.join(AT, "ndk", n)
        if os.path.isfile(p): shutil.copy2(p, os.path.join(lic, f"android-ndk-{n}.txt"))
    shutil.copy2(LOCK, lic)
    for d, n in ((os.path.join(AT, "ffmpeg", "share", "licenses"), "ffmpeg"), (os.path.join(AT, "SDL3", "share", "licenses", "SDL3"), "SDL3")):
        if os.path.isdir(d): shutil.copytree(d, os.path.join(lic, n), dirs_exist_ok=True)
    for name, ver in (("pycryptodome", PYCRYPTODOME), ("capstone", CAPSTONE)):
        src = os.path.join(WORK, "src", f"{name}-{ver}")
        for f in os.listdir(src):
            if f.upper().startswith(("LICENSE", "LICENCE", "COPYING")) and os.path.isfile(os.path.join(src, f)):
                shutil.copy2(os.path.join(src, f), os.path.join(lic, f"{name}-{f}"))
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(lic, "Encore-LICENSE.txt"))
    shutil.copy2(os.path.join(ROOT, "THIRD_PARTY.md"), lic)
    # tools.zip, and its id: the app unpacks it again when the id changes
    v, n = version()
    tz = os.path.join(stage, "tools.zip"); tid = hashlib.sha256(f"{v} {n}".encode())
    with zipfile.ZipFile(tz, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for d, _ds, fs in sorted(os.walk(tools)):
            for f in sorted(fs):
                p = os.path.join(d, f); rel = os.path.relpath(p, tools)
                if os.path.islink(p): continue
                z.write(p, rel); tid.update(rel.encode())
    say(f"tools.zip: {os.path.getsize(tz) / 1048576:.0f} MB")
    apk = package(stage, native, tz, tid.hexdigest(), v, n)
    say(f"builder: {apk} ({os.path.getsize(apk) / 1048576:.0f} MB, {v} build {n})")
    shutil.rmtree(stage, ignore_errors=True)
    unmount_work()


def java_tool(name):
    jh = os.environ.get("JAVA_HOME")
    if not jh and sys.platform == "darwin":
        jh = subprocess.run(["/usr/libexec/java_home"], capture_output=True, text=True).stdout.strip()
    p = os.path.join(jh, "bin", name) if jh else shutil.which(name)
    if not p or not os.path.exists(p): die(f"no {name}: install a JDK (17 or newer)")
    return p


def package(stage, native, tz, tid, v, n):
    bt, plat, sdl = os.path.join(AT, "build-tools"), os.path.join(AT, "platform", "android.jar"), os.path.join(AT, "SDL3")
    work = os.path.join(stage, "apk"); os.makedirs(work)
    manifest = f'''<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{PKG}"
    android:versionCode="{n}" android:versionName="{v}-b{n}" android:installLocation="auto">
  <uses-feature android:glEsVersion="0x00020000"/>
  <uses-feature android:name="android.hardware.vulkan.version" android:version="0x401000" android:required="true"/>
  <uses-feature android:name="android.hardware.touchscreen" android:required="false"/>
  <uses-feature android:name="android.hardware.gamepad" android:required="false"/>
  <uses-permission android:name="android.permission.VIBRATE"/>
  <uses-permission android:name="android.permission.INTERNET"/>
  <uses-permission android:name="android.permission.MANAGE_EXTERNAL_STORAGE"/>
  <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" android:maxSdkVersion="32"/>
  <uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" android:maxSdkVersion="29"/>
  <application android:label="Encore" android:icon="@mipmap/ic_launcher" android:allowBackup="false" android:hardwareAccelerated="true"
      android:requestLegacyExternalStorage="true" android:extractNativeLibs="true" android:appCategory="game" android:isGame="true"
      android:largeHeap="true" android:debuggable="true" android:theme="@android:style/Theme.Material.NoActionBar.Fullscreen">
    <activity android:name=".BuilderActivity" android:exported="true" android:launchMode="singleTask" android:screenOrientation="sensorLandscape"
        android:configChanges="orientation|screenSize|screenLayout|keyboard|keyboardHidden|navigation|uiMode">
      <intent-filter><action android:name="android.intent.action.MAIN"/><category android:name="android.intent.category.LAUNCHER"/></intent-filter>
    </activity>
    <activity android:name=".GameActivity" android:exported="false" android:process=":game" android:screenOrientation="sensorLandscape"
        android:launchMode="singleInstance" android:theme="@android:style/Theme.Black.NoTitleBar.Fullscreen"
        android:configChanges="layoutDirection|locale|orientation|uiMode|screenLayout|screenSize|smallestScreenSize|keyboard|keyboardHidden|navigation"
        android:preferMinimalPostProcessing="true" android:resizeableActivity="false"/>
    <profileable android:shell="true"/>
  </application>
</manifest>
'''
    with open(os.path.join(work, "AndroidManifest.xml"), "w", encoding="utf-8") as f: f.write(manifest)
    res = os.path.join(work, "res", "mipmap-xxxhdpi"); os.makedirs(res)
    shutil.copyfile(os.path.join(ROOT, "assets", "brand", "png", "icon-256.png"), os.path.join(res, "ic_launcher.png"))
    javac = java_tool("javac"); jenv = dict(os.environ); jenv["PATH"] = os.path.dirname(javac) + os.pathsep + jenv.get("PATH", "")
    srcs = sorted(os.path.join(dp, f) for top in (os.path.join(sdl, "java"), os.path.join(HERE, "java")) for dp, _, fs in os.walk(top) for f in fs if f.endswith(".java") and not f.startswith("._"))
    classes = os.path.join(work, "classes"); os.makedirs(classes)
    run([javac, "-nowarn", "-encoding", "UTF-8", "-source", "11", "-target", "11", "-cp", plat, "-d", classes] + srcs, env=jenv)
    cls = sorted(os.path.join(dp, f) for dp, _, fs in os.walk(classes) for f in fs if f.endswith(".class"))
    run([os.path.join(bt, "d8"), "--release", "--min-api", str(API), "--lib", plat, "--output", work] + cls, env=jenv)
    aapt2 = os.path.join(bt, "aapt2")
    run([aapt2, "compile", "--dir", os.path.join(work, "res"), "-o", os.path.join(work, "res.zip")])
    unsigned = os.path.join(work, "unsigned.apk")
    run([aapt2, "link", "-o", unsigned, "-I", plat, "--manifest", os.path.join(work, "AndroidManifest.xml"), "--min-sdk-version", str(API),
         "--target-sdk-version", "35", "--version-code", str(n), "--version-name", f"{v}-b{n}", os.path.join(work, "res.zip")])
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(work, "classes.dex"), "classes.dex")
        z.write(os.path.join(sdl, "lib", "libSDL3.so"), "lib/arm64-v8a/libSDL3.so")
        for f in sorted(os.listdir(native)): z.write(os.path.join(native, f), f"lib/arm64-v8a/{f}")
        z.writestr("assets/tools-id.txt", tid + "\n")
        z.write(tz, "assets/tools.zip", compress_type=zipfile.ZIP_STORED)
    aligned = os.path.join(work, "aligned.apk")
    run([os.path.join(bt, "zipalign"), "-f", "-P", "16", "4", unsigned, aligned])
    ks = os.path.join(OUTD, "encore-builder.keystore")
    if not os.path.isfile(ks):   # (made once: an APK signed with another key won't install over this one -- keep it)
        run([java_tool("keytool"), "-genkeypair", "-keystore", ks, "-storepass", "android", "-keypass", "android", "-alias", "encore",
             "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000", "-dname", "CN=Encore Builder"], env=jenv, capture_output=True)
    apk = os.path.join(OUTD, f"Encore-Builder-{v}-android.apk")
    run([os.path.join(bt, "apksigner"), "sign", "--ks", ks, "--ks-pass", "pass:android", "--key-pass", "pass:android", "--ks-key-alias", "encore",
         "--out", apk, aligned], env=jenv)
    for old in glob.glob(os.path.join(glob.escape(OUTD), "Encore-Builder-*.apk")):
        if old != apk: os.remove(old)
    return apk


# ---- the device

def adb(*a, check=True, capture=False, timeout=3600):
    r = subprocess.run([ADB] + [str(x) for x in a], capture_output=capture, timeout=timeout)
    if check and r.returncode:
        say(f"adb {' '.join(str(x) for x in a)[:200]}: failed ({r.returncode})" + (f": {(r.stderr or b'').decode(errors='replace')[-300:]}" if capture else ""))
        sys.exit(1)
    return r


def pick_device():
    """the Moto (ZD222PC258) when several devices are attached (another project's handheld may be paired too)"""
    if os.environ.get("ANDROID_SERIAL"): return
    out = subprocess.run([ADB, "devices"], capture_output=True, text=True).stdout
    devs = [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]
    if not devs: die("no device: plug it in (USB debugging on) or pair it for wireless debugging")
    os.environ["ANDROID_SERIAL"] = "ZD222PC258" if "ZD222PC258" in devs else devs[0]
    say(f"device {os.environ['ANDROID_SERIAL']}")


def newest_apk():
    a = sorted(glob.glob(os.path.join(glob.escape(OUTD), "Encore-Builder-*.apk")), key=os.path.getmtime)
    if not a: die("no builder APK yet: android_builder.py build")
    return a[-1]


def sh(cmd, check=False): return (adb("shell", cmd, capture=True, check=check).stdout or b"").decode(errors="replace")


def push_inputs():
    """this Mac's firmware file and each game in its library (the decrypted copy: Encore adds a decrypted folder as it is) into
    Documents/Encore/Import"""
    imp = "/sdcard/Documents/Encore/Import"; adb("shell", "mkdir", "-p", imp)
    pup = os.path.join(os.path.expanduser("~"), "Downloads", "PSVUPDAT.PUP")
    if os.path.isfile(pup): adb("push", "--sync", pup, f"{imp}/PSVUPDAT.PUP"); say("firmware file pushed")
    lib = os.path.join(library_dir(ROOT), "decrypted")
    titles = [t for t in (sys.argv[2:] or ["PCSE01274"])]
    for t in titles:
        app0 = os.path.join(lib, t, "app0")
        if not os.path.isdir(app0): say(f"{t}: not in this Mac's library"); continue
        t0 = time.time(); adb("push", "--sync", app0 + "/.", f"{imp}/{t}/")
        say(f"{t}: pushed ({time.time() - t0:.0f} s)")


def log(out):
    parts = []
    parts.append("==== builder.log (last 400 lines)\n" + sh(f"tail -n 400 /sdcard/Android/data/{PKG}/files/builder.log"))
    s = sh(f"run-as {PKG} sh -c 'ls -t files/library/decrypted/*/recomp/session.log 2>/dev/null | head -1'").strip()
    if s: parts.append(f"==== {s} (last 300 lines)\n" + sh(f"run-as {PKG} tail -n 300 {s}"))
    parts.append("==== logcat (last 200 lines)\n" + (adb("logcat", "-d", "-t", "200", capture=True, check=False).stdout or b"").decode(errors="replace"))
    text = "\n".join(parts)
    with open(out, "w") as f: f.write(text)
    print(text[-6000:])


def files(out):
    text = ("==== Import\n" + sh("ls -la /sdcard/Documents/Encore/Import /sdcard/Documents/Encore/Import/* 2>&1 | head -60") +
            "\n==== app files\n" + sh(f"run-as {PKG} sh -c 'ls -la files files/bin files/library files/library/decrypted files/library/firmware 2>&1; du -sh files/tools files/library 2>&1'") +
            "\n==== free\n" + sh("df -h /data /sdcard 2>&1"))
    with open(out, "w") as f: f.write(text)
    print(text)


def main(argv):
    if not argv: print(__doc__); return 1
    a = argv[0]
    if a == "toolchain": toolchain(); say("builder toolchain ready"); return 0
    if a == "build": build(); return 0
    pick_device()
    act = f"{PKG}/.BuilderActivity"
    if a == "install":
        apk = newest_apk(); say(f"installing {os.path.basename(apk)}")
        adb("install", "-r", "-g", apk)
        adb("shell", "appops", "set", "--uid", PKG, "MANAGE_EXTERNAL_STORAGE", "allow", check=False, capture=True)
    elif a == "uninstall": adb("uninstall", PKG, check=False)
    elif a == "start": adb("shell", "am", "start", "-n", act)
    elif a == "auto": adb("shell", "am", "start", "-n", act, "--es", "auto", "build")
    elif a == "stop": adb("shell", "am", "force-stop", PKG)
    elif a == "clear": adb("shell", "pm", "clear", PKG)
    elif a == "push_inputs": push_inputs()
    elif a == "log": log(argv[1])
    elif a == "files": files(argv[1])
    elif a == "shot":
        r = adb("exec-out", "screencap", "-p", capture=True)
        with open(argv[1], "wb") as f: f.write(r.stdout)
        say(f"screen: {argv[1]}")
    elif a == "tap": adb("shell", "input", "tap", argv[1], argv[2])
    elif a == "key": adb("shell", "input", "keyevent", argv[1])
    elif a == "back": adb("shell", "input", "keyevent", "KEYCODE_BACK")
    elif a == "profile": die("profile: not for the builder yet")
    else: print(__doc__); return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
