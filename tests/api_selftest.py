"""M1 self-test for ModelBrowser (isolated temp copy of publish/).

Covers:
  * shell launch + token injection + health (both restart cycles)
  * library scan, list/search/sort/source filters, rename
  * GLB / thumbnail file serving + auth
  * lighting priority (model > global > builtin), save / clear / validation,
    corrupted-file fallback with warning, persistence across restart
  * viewer page served at /view/<id> and real headless render of /view/<id>?thumb=1

Usage:
  python tests/api_selftest.py [--exe publish\\ModelBrowser.exe] [--keep]
"""
import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ID_A = "20261220-150000-aaaa"
ID_B = "20261220-150001-bbbb"


def http(url, method="GET", token=None, body=None, timeout=20):
    data = None
    headers = {}
    if token:
        headers["X-MB-Token"] = token
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif isinstance(body, str):
            data = body.encode("utf-8")
            headers["Content-Type"] = "application/json"
        else:
            data = body
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def jbody(raw):
    return json.loads(raw.decode("utf-8"))


def make_triangle_glb():
    positions = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    indices = struct.pack("<3H", 0, 1, 2) + b"\x00\x00"
    bin_data = positions + indices
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "materials": [{"name": "TriMat", "pbrMetallicRoughness": {"baseColorFactor": [0.4, 0.7, 1.0, 1.0]}}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3", "min": [0, 0, 0], "max": [1, 1, 0]},
            {"bufferView": 1, "componentType": 5123, "count": 3, "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 36, "target": 34962},
            {"buffer": 0, "byteOffset": 36, "byteLength": 6, "target": 34963},
        ],
        "buffers": [{"byteLength": len(bin_data)}],
    }
    jb = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    jb += b" " * ((4 - len(jb) % 4) % 4)
    bb = bin_data + b"\x00" * ((4 - len(bin_data) % 4) % 4)
    total = 12 + 8 + len(jb) + 8 + len(bb)
    out = struct.pack("<III", 0x46546C67, 2, total)
    out += struct.pack("<II", len(jb), 0x4E4F534A) + jb
    out += struct.pack("<II", len(bb), 0x004E4942) + bb
    return out


def find_browser():
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    cands = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(local, r"Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def prepare_fixtures(work, sample_glb, thumb_png):
    models = os.path.join(work, "data", "models")
    os.makedirs(models, exist_ok=True)
    a = os.path.join(models, ID_A)
    os.makedirs(a, exist_ok=True)
    shutil.copyfile(sample_glb, os.path.join(a, "model.glb"))
    shutil.copyfile(thumb_png, os.path.join(a, "thumbnail.png"))
    rec_a = {
        "version": 1, "id": ID_A, "name": "Preview_June", "sourceType": "p2c",
        "sourceFile": "Preview_June.assetbundle", "importedAt": "2026-12-20T15:00:00+08:00",
        "glb": {"file": "model.glb", "bytes": os.path.getsize(sample_glb), "sha256": "",
                "vertices": 444802, "triangles": 455168, "meshes": 45, "materials": 45},
        "thumbnail": {"file": "thumbnail.png", "width": 720, "height": 900,
                      "generatedAt": "2026-12-20T15:00:10+08:00"},
    }
    with open(os.path.join(a, "model.json"), "w", encoding="utf-8") as f:
        json.dump(rec_a, f, ensure_ascii=False, indent=2)

    b = os.path.join(models, ID_B)
    os.makedirs(b, exist_ok=True)
    glb_b = make_triangle_glb()
    with open(os.path.join(b, "model.glb"), "wb") as f:
        f.write(glb_b)
    rec_b = {
        "version": 1, "id": ID_B, "name": "Triangle Sample", "sourceType": "glb",
        "sourceFile": "Triangle.glb", "importedAt": "2026-12-20T15:00:01+08:00",
        "glb": {"file": "model.glb", "bytes": len(glb_b), "sha256": "",
                "vertices": 3, "triangles": 1, "meshes": 1, "materials": 1},
        "thumbnail": None,
    }
    with open(os.path.join(b, "model.json"), "w", encoding="utf-8") as f:
        json.dump(rec_b, f, ensure_ascii=False, indent=2)


class App:
    def __init__(self, work, exe):
        self.work = work
        self.exe = exe
        self.proc = None
        self.base = None
        self.token = None
        self.log = os.path.join(work, "data", "logs", "shell.log")

    def launch(self):
        offset = os.path.getsize(self.log) if os.path.isfile(self.log) else 0
        env = os.environ.copy()
        env["MODELBROWSER_SETTINGS"] = os.path.join(self.work, "settings.json")
        self.proc = subprocess.Popen([self.exe], cwd=self.work, env=env)
        deadline = time.time() + 45
        port = None
        ready = False
        while time.time() < deadline:
            if os.path.isfile(self.log):
                with open(self.log, encoding="utf-8-sig", errors="replace") as f:
                    f.seek(offset)
                    text = f.read()
                m = re.search(r"baseUrl=http://127\.0\.0\.1:(\d+)/", text)
                if m:
                    port = int(m.group(1))
                if port and "WEB_READY" in text:
                    if "restarting webview" in text:
                        ready = "WEB_READY" in text.split("restarting webview")[-1]
                    else:
                        ready = True
                if port and ready:
                    break
            time.sleep(0.25)
        if not port:
            raise AssertionError("local server did not start within 45s (log=%s)" % self.log)
        if not ready:
            raise AssertionError("page did not become ready within 45s (port=%d)" % port)
        self.base = "http://127.0.0.1:%d" % port
        st, html = http(self.base + "/")
        m = re.search(r'window\.__MB_TOKEN__="([0-9a-f]+)"', html.decode("utf-8", "replace"))
        assert m, "token not injected into index.html"
        self.token = m.group(1)
        return self.base

    def close(self):
        if self.proc is not None:
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                           capture_output=True)
            try:
                self.proc.wait(timeout=8)
            except Exception:
                pass
            self.proc = None
        time.sleep(0.5)

    def get(self, path, token=True, timeout=20):
        return http(self.base + path, token=self.token if token else None, timeout=timeout)

    def jget(self, path, token=True):
        st, raw = self.get(path, token=token)
        return st, jbody(raw) if raw[:1] in (b"{", b"[") else raw

    def req(self, path, method, body=None, token=True, timeout=20):
        st, raw = http(self.base + path, method=method, token=self.token if token else None,
                       body=body, timeout=timeout)
        return st, jbody(raw) if raw[:1] in (b"{", b"[") else raw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=os.path.join(ROOT, "publish", "ModelBrowser.exe"))
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    exe_src = os.path.abspath(args.exe)
    pub = os.path.dirname(exe_src)
    sample = os.path.join(ROOT, "data", "tmp", "sample.glb")
    thumb = os.path.join(ROOT, "docs", "m0-thumb.png")
    assert os.path.isfile(exe_src), exe_src
    assert os.path.isdir(os.path.join(pub, "web")), "publish/web missing"
    assert os.path.isfile(sample), "fixture sample.glb missing"
    assert os.path.isfile(thumb), "fixture thumbnail missing"

    work = os.path.join(tempfile.gettempdir(), "mb_m1_test")
    if os.path.isdir(work):
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    exe = os.path.join(work, "ModelBrowser.exe")
    shutil.copyfile(exe_src, exe)
    shutil.copytree(os.path.join(pub, "web"), os.path.join(work, "web"))
    prepare_fixtures(work, sample, thumb)

    app = App(work, exe)
    try:
        # ---------------------------------------------------------- launch --
        base = app.launch()
        print("PASS  shell launched on", base)
        st, html = http(base + "/")
        html = html.decode("utf-8", "replace")
        assert st == 200 and "模型库" in html and "app.js" in html, "index page content"
        print("PASS  index page served with token")

        # ------------------------------------------------------------ auth --
        st, _ = app.jget("/api/health", token=False)
        assert st == 401, st
        st, h = app.jget("/api/health")
        assert st == 200 and h.get("stage") == "M3" and h.get("modelCount") == 2, h
        print("PASS  health stage=M3 modelCount=2, token required")

        # ------------------------------------------------------ model list --
        st, res = app.jget("/api/models")
        assert st == 200 and res["total"] == 2 and res["matched"] == 2, res
        ids = [m["id"] for m in res["items"]]
        assert ids == [ID_B, ID_A], ("imported desc order", ids)
        assert res["counts"] == {"all": 2, "glb": 1, "p2c": 1}, res["counts"]
        a = [m for m in res["items"] if m["id"] == ID_A][0]
        b = [m for m in res["items"] if m["id"] == ID_B][0]
        assert a["hasThumbnail"] is True and a["thumbVersion"] > 0, a
        assert a["sourceType"] == "p2c" and a["sourceFile"] == "Preview_June.assetbundle", a
        assert a["glb"]["triangles"] == 455168 and a["glb"]["bytes"] == os.path.getsize(sample), a
        assert b["hasThumbnail"] is False and b["sourceType"] == "glb", b

        st, res = app.jget("/api/models?q=preview")
        assert [m["id"] for m in res["items"]] == [ID_A], res["items"]
        st, res = app.jget("/api/models?q=triangle")
        assert [m["id"] for m in res["items"]] == [ID_B], res["items"]
        st, res = app.jget("/api/models?source=p2c")
        assert [m["id"] for m in res["items"]] == [ID_A], res["items"]
        st, res = app.jget("/api/models?sort=size")
        assert [m["id"] for m in res["items"]] == [ID_A, ID_B], res["items"]
        st, res = app.jget("/api/models?sort=name")
        assert [m["name"] for m in res["items"]] == ["Preview_June", "Triangle Sample"], res["items"]
        print("PASS  list/search/sort/source filters")

        # ------------------------------------------------------- file serve --
        st, glb = app.get("/api/models/%s/file/model.glb" % ID_A)
        assert st == 200 and glb[:4] == b"glTF" and len(glb) == os.path.getsize(sample), (st, len(glb))
        st, _ = app.get("/api/models/%s/file/model.glb" % ID_A, token=False)
        assert st == 401, st
        st, png = app.get("/api/models/%s/thumb" % ID_A)
        assert st == 200 and png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) == os.path.getsize(thumb), st
        st, _ = app.jget("/api/models/%s/thumb" % ID_B)
        assert st == 404, st
        st, _ = app.jget("/api/models/bad-id")
        assert st == 400, st
        st, _ = app.jget("/api/models/20261220-000000-0000")
        assert st == 404, st
        print("PASS  GLB + thumbnail serving, auth, id validation")

        # ---------------------------------------------- lighting: builtin --
        st, la = app.jget("/api/models/%s/lighting" % ID_A)
        assert st == 200 and la["source"] == "builtin" and la["hasModel"] is False, la
        assert la["hasGlobal"] is False and la["warnings"] == [], la
        assert la["config"]["ambient"] == 1 and la["config"]["exposure"] == 0.94, la["config"]
        lights = {l["id"]: l for l in la["config"]["lights"]}
        assert lights["key"] == {"id": "key", "m": 1, "c": "#fff0dc"}, lights
        assert lights["rim"]["c"] == "#d8e5ff" and lights["top"]["c"] == "#fff7ec", lights
        assert la["builtin"] == la["config"], "builtin echoed"

        custom_model = {
            "version": 1,
            "lights": [
                {"id": "key", "m": 1.4, "c": "#FF3366"},
                {"id": "fill", "m": 0.8, "c": "#11cc88"},
                {"id": "rim", "m": 1.2, "c": "#4455ff"},
                {"id": "top", "m": 0.9, "c": "#ffeeaa"},
            ],
            "ambient": 1.25, "exposure": 1.1,
        }
        st, la = app.req("/api/models/%s/lighting" % ID_A, "PUT", custom_model)
        assert st == 200 and la["source"] == "model" and la["hasModel"] is True, la
        cm = la["config"]
        assert cm["ambient"] == 1.25 and cm["exposure"] == 1.1, cm
        cm_lights = {l["id"]: l for l in cm["lights"]}
        assert cm_lights["key"] == {"id": "key", "m": 1.4, "c": "#ff3366"}, cm_lights
        assert cm_lights["fill"]["c"] == "#11cc88", cm_lights
        st, la2 = app.jget("/api/models/%s/lighting" % ID_A)
        assert la2["source"] == "model" and la2["config"] == cm, la2
        assert os.path.isfile(os.path.join(work, "data", "models", ID_A, "lighting.json"))
        print("PASS  save model lighting -> source=model, persisted to lighting.json")

        # ----------------------------------------------- lighting: global --
        global_cfg = {
            "version": 1,
            "lights": [
                {"id": "key", "m": 0.7, "c": "#123456"},
                {"id": "fill", "m": 0.9, "c": "#234567"},
                {"id": "rim", "m": 1.1, "c": "#345678"},
                {"id": "top", "m": 0.6, "c": "#456789"},
            ],
            "ambient": 0.6, "exposure": 0.8,
        }
        st, g = app.req("/api/config/lighting", "PUT", global_cfg)
        assert st == 200 and g["source"] == "global" and g["hasGlobal"] is True, g
        assert g["config"]["ambient"] == 0.6 and g["config"]["exposure"] == 0.8, g

        st, la = app.jget("/api/models/%s/lighting" % ID_A)
        assert la["source"] == "model" and la["config"] == cm, ("model must win over global", la)
        st, lb = app.jget("/api/models/%s/lighting" % ID_B)
        assert lb["source"] == "global" and lb["hasGlobal"] is True and lb["hasModel"] is False, lb
        assert lb["config"]["ambient"] == 0.6 and lb["config"]["lights"][0]["c"] == "#123456", lb
        st, gg = app.jget("/api/config/lighting")
        assert gg["source"] == "global" and gg["config"] == g["config"], gg
        print("PASS  global default applies to B only; A keeps model config")

        st, la = app.req("/api/models/%s/lighting" % ID_A, "DELETE")
        assert st == 200 and la["source"] == "global" and la["hasModel"] is False, la
        assert la["config"] == g["config"], la
        assert not os.path.exists(os.path.join(work, "data", "models", ID_A, "lighting.json"))
        print("PASS  clear model lighting falls back to global")

        # ---------------------------------------------------- validation --
        bad = json.loads(json.dumps(custom_model))
        bad["lights"][0]["m"] = 9
        st, err = app.req("/api/models/%s/lighting" % ID_A, "PUT", bad)
        assert st == 400 and "0~3" in err.get("error", ""), (st, err)
        st, err = app.req("/api/models/%s/lighting" % ID_A, "PUT", "{not json")
        assert st == 400 and err.get("error"), (st, err)
        bad2 = json.loads(json.dumps(custom_model))
        bad2["lights"][1]["c"] = "red"
        st, err = app.req("/api/models/%s/lighting" % ID_A, "PUT", bad2)
        assert st == 400, (st, err)
        bad3 = json.loads(json.dumps(custom_model))
        bad3["lights"] = bad3["lights"][:3]
        st, err = app.req("/api/models/%s/lighting" % ID_A, "PUT", bad3)
        assert st == 400, (st, err)
        bad4 = json.loads(json.dumps(custom_model))
        bad4["exposure"] = 5
        st, err = app.req("/api/models/%s/lighting" % ID_A, "PUT", bad4)
        assert st == 400, (st, err)
        st, err = app.req("/api/config/lighting", "PUT", bad)
        assert st == 400, (st, err)
        print("PASS  invalid lighting payloads rejected with 400")

        # --------------------------------------- corrupted file fallback --
        corrupt = os.path.join(work, "data", "models", ID_A, "lighting.json")
        with open(corrupt, "w", encoding="utf-8") as f:
            f.write("{broken json")
        st, la = app.jget("/api/models/%s/lighting" % ID_A)
        assert st == 200 and la["source"] == "global" and la["hasModel"] is True, la
        assert la["warnings"] and "忽略" in la["warnings"][0], la
        os.remove(corrupt)

        # corrupt global file -> B falls back to builtin with warning
        gpath = os.path.join(work, "data", "config", "lighting.default.json")
        good_global = open(gpath, "rb").read()
        with open(gpath, "w", encoding="utf-8") as f:
            f.write(json.dumps({"version": 1, "lights": [], "ambient": 1, "exposure": 1}))
        st, lb = app.jget("/api/models/%s/lighting" % ID_B)
        assert lb["source"] == "builtin" and lb["hasGlobal"] is True and lb["warnings"], lb
        with open(gpath, "wb") as f:
            f.write(good_global)
        print("PASS  corrupt model/global lighting ignored with warning + fallback")

        # ---------------------------------------------------- rename model --
        st, rb = app.req("/api/models/%s/rename" % ID_B, "POST", {"name": "三角样本"})
        assert st == 200 and rb["name"] == "三角样本", rb
        st, err = app.req("/api/models/%s/rename" % ID_B, "POST", {"name": "   "})
        assert st == 400, (st, err)
        st, res = app.jget("/api/models?q=" + urllib.request.quote("三角"))
        assert [m["id"] for m in res["items"]] == [ID_B], res["items"]
        print("PASS  rename + Chinese search")

        # ------------------------------------------------ viewer pages --
        st, raw = app.get("/view/%s" % ID_A)
        vh = raw.decode("utf-8", "replace")
        assert st == 200 and "/js/viewer.js" in vh and "/libs/three.min.js" in vh and app.token in vh, st
        assert "光照 / 材质" in vh and "保存为此模型" in vh and "设为全局默认" in vh, "viewer panel markup"
        st, _ = app.get("/view/not-an-id")
        assert st == 404, st
        print("PASS  /view/<id> serves viewer.html with token")

        # -------------------------------------- real headless viewer render --
        browser = find_browser()
        if browser:
            shot = os.path.join(work, "viewer_test.png")
            profile = os.path.join(work, "chrome_profile")
            url = base + "/view/%s?thumb=1&t=%s" % (ID_A, app.token)
            cmd = [
                browser, "--headless=new", "--no-proxy-server", "--disable-extensions",
                "--hide-scrollbars", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                "--ignore-gpu-blocklist", "--force-device-scale-factor=1", "--no-first-run",
                "--no-default-browser-check", "--user-data-dir=" + profile,
                "--window-size=720,900", "--virtual-time-budget=20000",
                "--screenshot=" + shot, url,
            ]
            t0 = time.time()
            r = subprocess.run(cmd, capture_output=True, timeout=120)
            assert os.path.isfile(shot) and os.path.getsize(shot) > 50000, (
                "headless viewer screenshot failed", r.returncode, time.time() - t0,
                r.stderr.decode("utf-8", "replace")[-500:])
            head = open(shot, "rb").read(24)
            w, h = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            assert (w, h) == (720, 900), (w, h)
            print("PASS  headless rendered /view/<id>?thumb=1 -> %dx%d PNG, %d bytes, %.1fs" % (
                w, h, os.path.getsize(shot), time.time() - t0))
        else:
            print("SKIP  headless viewer render (no Chrome/Edge found)")

        # ------------------------------------------- restart persistence --
        # Save a distinct model preset for A right before restart.
        custom2 = json.loads(json.dumps(custom_model))
        custom2["lights"][3]["c"] = "#aabbcc"
        custom2["exposure"] = 1.33
        st, la = app.req("/api/models/%s/lighting" % ID_A, "PUT", custom2)
        assert st == 200 and la["source"] == "model", la

        app.close()
        app.launch()
        st, la = app.jget("/api/models/%s/lighting" % ID_A)
        assert la["source"] == "model" and la["config"]["exposure"] == 1.33, la
        assert {l["id"]: l for l in la["config"]["lights"]}["top"]["c"] == "#aabbcc", la
        st, lb = app.jget("/api/models/%s/lighting" % ID_B)
        assert lb["source"] == "global" and lb["config"]["ambient"] == 0.6, lb
        st, res = app.jget("/api/models")
        names = {m["id"]: m["name"] for m in res["items"]}
        assert names[ID_B] == "三角样本", names
        print("PASS  lighting + rename persist across restart")

        print("M1 SELFTEST PASS")
    finally:
        app.close()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print("kept workdir:", work)


if __name__ == "__main__":
    main()
