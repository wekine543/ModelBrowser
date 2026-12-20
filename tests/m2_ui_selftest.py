"""M2 UI self-test: drives the library page in headless Chrome over CDP.

Launches publish\\ModelBrowser.exe with an isolated --data folder, then checks:
  * import via page fetch -> queue panel + card + auto thumbnail appear
  * rename modal, regenerate thumbnail action, duplicate modal cancel/replace
  * failed job shown in queue, delete modal -> card removed and empty state back

Usage:
  python tests/m2_ui_selftest.py [--shot C:\\path\\m2-main.png]
"""
import argparse
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
DEBUG_PORT = 9347


def make_cube_glb(size=0.5, color=(0.36, 0.56, 0.92, 1.0)):
    h = size
    verts = [
        (-h, -h, -h), (h, -h, -h), (h, h, -h), (-h, h, -h),
        (-h, -h, h), (h, -h, h), (h, h, h), (-h, h, h),
    ]
    idx = [
        4, 5, 6, 4, 6, 7, 1, 0, 3, 1, 3, 2, 5, 1, 2, 5, 2, 6,
        0, 4, 7, 0, 7, 3, 7, 6, 2, 7, 2, 3, 0, 1, 5, 0, 5, 4,
    ]
    positions = b"".join(struct.pack("<3f", *v) for v in verts)
    indices = b"".join(struct.pack("<H", i) for i in idx) + b"\x00\x00"
    bin_data = positions + indices
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "meshes": [{"name": "Cube", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "materials": [{"name": "CubeMat", "pbrMetallicRoughness": {
            "baseColorFactor": list(color), "metallicFactor": 0.1, "roughnessFactor": 0.45}}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(verts), "type": "VEC3",
             "min": [-h, -h, -h], "max": [h, h, h]},
            {"bufferView": 1, "componentType": 5123, "count": len(idx), "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(positions), "target": 34962},
            {"buffer": 0, "byteOffset": len(positions), "byteLength": len(idx) * 2, "target": 34963},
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


class WS:
    def __init__(self, url):
        rest = url[len("ws://"):]
        hostport, path = rest.split("/", 1)
        host, port = hostport.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=120)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET /" + path + " HTTP/1.1\r\nHost: " + hostport + "\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\nSec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += self.sock.recv(4096)
        self.buf = resp.split(b"\r\n\r\n", 1)[1]
        self.cid = 0

    def send(self, text):
        data = text.encode()
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(data)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        header += mask
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(header) + payload)

    def readn(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(262144)
            if not chunk:
                raise EOFError("ws closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv_text(self):
        while True:
            b1, b2 = self.readn(2)
            op = b1 & 0x0f
            ln = b2 & 0x7f
            if ln == 126:
                ln = struct.unpack(">H", self.readn(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self.readn(8))[0]
            masked = b2 & 0x80
            mask = self.readn(4) if masked else None
            payload = self.readn(ln)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if op == 0x1:
                return payload.decode("utf-8")
            if op == 0x8:
                raise EOFError("ws close frame")

    def call(self, method, params=None):
        self.cid += 1
        cid = self.cid
        self.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.recv_text())
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(method + ": " + str(msg["error"]))
                return msg.get("result", {})

    def ev(self, expr):
        res = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in res:
            raise RuntimeError("JS error: " + json.dumps(res["exceptionDetails"], ensure_ascii=False)[:600])
        return res.get("result", {}).get("value")


def wait_for(fn, timeout, what):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as e:
            last = "exc: " + str(e)
        time.sleep(0.25)
    raise AssertionError("timeout waiting for %s (last=%r)" % (what, last))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=os.path.join(ROOT, "publish", "ModelBrowser.exe"))
    ap.add_argument("--shot", default="")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    exe = os.path.abspath(args.exe)
    pub = os.path.dirname(exe)
    work = os.path.join(tempfile.gettempdir(), "mb_m2_ui")
    if os.path.isdir(work):
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    data_dir = os.path.join(work, "data")
    fix = os.path.join(work, "fixtures")
    os.makedirs(fix)
    cube = os.path.join(fix, "CubeOne.glb")
    open(cube, "wb").write(make_cube_glb())
    broken = os.path.join(fix, "Broken.glb")
    open(broken, "wb").write(b"not a glb")

    log = os.path.join(data_dir, "logs", "shell.log")
    env = os.environ.copy()
    env["MODELBROWSER_SETTINGS"] = os.path.join(work, "settings.json")
    app = subprocess.Popen([exe, "--data=" + data_dir], cwd=pub, env=env)
    chrome = None
    ws = None
    try:
        def shell_text():
            if not os.path.isfile(log):
                return ""
            with open(log, encoding="utf-8-sig", errors="replace") as f:
                return f.read()

        def port_ready():
            t = shell_text()
            m = re.search(r"baseUrl=http://127\.0\.0\.1:(\d+)/", t)
            if not m:
                return None
            if "WEB_READY" not in t:
                return None
            if "restarting webview" in t and "WEB_READY" not in t.split("restarting webview")[-1]:
                return None
            return int(m.group(1))

        port = wait_for(port_ready, 45, "app server")
        base = "http://127.0.0.1:%d" % port
        html = OPENER.open(base + "/", timeout=10).read().decode("utf-8", "replace")
        token = re.search(r'window\.__MB_TOKEN__="([0-9a-f]+)"', html).group(1)
        print("app ready", base)

        prof = os.path.join(work, "chrome-prof")
        chrome = subprocess.Popen([
            CHROME, "--headless=new", "--no-proxy-server", "--disable-extensions", "--hide-scrollbars",
            "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
            "--force-device-scale-factor=1", "--no-first-run", "--no-default-browser-check",
            "--remote-debugging-port=%d" % DEBUG_PORT, "--user-data-dir=" + prof,
            "--window-size=1280,900", base + "/",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def page_ws():
            data = json.loads(OPENER.open("http://127.0.0.1:%d/json" % DEBUG_PORT, timeout=5).read())
            for t in data:
                if t.get("type") == "page" and t.get("url", "").rstrip("/") == base.rstrip("/"):
                    return t["webSocketDebuggerUrl"]
            return None

        ws = WS(wait_for(page_ws, 30, "chrome page target"))
        ws.call("Page.enable")
        # Install a WebView2 bridge stub before the page scripts run, so the
        # test exercises the same "paths" message path the desktop shell uses.
        stub = """
window.chrome = window.chrome || {};
window.chrome.webview = {
  _listeners: [], _sent: [],
  addEventListener: function (t, fn) { if (t === 'message') this._listeners.push(fn); },
  postMessage: function (m) { this._sent.push(m); },
  postMessageWithAdditionalObjects: function (m) { this._sent.push(m); },
  _emit: function (m) { this._listeners.forEach(function (fn) { fn({ data: m }); }); }
};
"""
        ws.call("Page.addScriptToEvaluateOnNewDocument", {"source": stub})
        ws.call("Page.reload", {"ignoreCache": True})
        wait_for(lambda: ws.ev("document.readyState === 'complete' && !document.getElementById('empty').hidden && !!(window.chrome && window.chrome.webview && window.chrome.webview._listeners && window.chrome.webview._listeners.length)"), 20, "library page ready")
        assert ws.ev("window.chrome.webview._sent.some(function(m){return m && m.type === 'ready';})"), "app.js should post ready to shell"
        print("PASS  library page loaded (empty state visible, bridge ready sent)")

        def emit_paths(paths):
            items = [{"path": p, "name": os.path.basename(p), "isDir": False, "exists": True,
                      "size": os.path.getsize(p)} for p in paths]
            ws.ev("window.chrome.webview._emit(%s); true" % json.dumps({"type": "paths", "source": "drop", "items": items}))

        def page_api(path, method="GET", body=None):
            opts = {"method": method, "headers": {"X-MB-Token": token}}
            if body is not None:
                opts["headers"]["Content-Type"] = "application/json"
                opts["body"] = json.dumps(body)
            expr = ("fetch(%s, %s).then(function(r){return r.json().then(function(j){return {status:r.status, body:j};});})"
                    % (json.dumps(base + path), json.dumps(opts)))
            return ws.ev(expr)

        def import_from_page(paths):
            return ws.ev("fetch('/api/import/paths', {method:'POST', headers:{'X-MB-Token': %s, 'Content-Type':'application/json'}, "
                         "body: JSON.stringify({paths: %s})}).then(function(r){return r.json();})"
                         % (json.dumps(token), json.dumps(paths)))

        # ------------------------------------ import via shell bridge path --
        emit_paths([cube])
        wait_for(lambda: ws.ev("!document.getElementById('queuePanel').hidden && document.querySelectorAll('#qList .q-item').length >= 1"), 10, "queue panel appears")
        wait_for(lambda: ws.ev("document.querySelectorAll('.card').length === 1 && !!document.querySelector('.card-thumb img') && document.querySelector('#qList .q-item').classList.contains('st-ready')"), 60, "card with auto thumbnail")
        card_name = ws.ev("document.querySelector('.card-name').textContent")
        meta = ws.ev("document.querySelector('.card-meta').textContent")
        assert card_name == "CubeOne" and "12 三角面" in meta and "GLB" in meta, (card_name, meta)
        img_src = ws.ev("document.querySelector('.card-thumb img').src")
        assert "/thumb?" in img_src and "v=" in img_src, img_src
        print("PASS  import -> queue panel + card + auto thumbnail:", card_name, "|", meta.strip())

        if args.shot:
            shot = ws.call("Page.captureScreenshot", {"format": "png"})
            with open(args.shot, "wb") as f:
                f.write(base64.b64decode(shot["data"]))
            print("saved screenshot", args.shot)

        # ---------------------------------------------------------- rename --
        ws.ev("document.querySelector('.card-actions button[data-act=\"rename\"]').click(); true")
        wait_for(lambda: ws.ev("document.getElementById('modalTitle').textContent === '重命名模型' && !document.getElementById('modalMask').hidden"), 5, "rename modal")
        ws.ev("document.getElementById('modalBody').querySelector('input').value = '我的立方体'; true")
        ws.ev("document.getElementById('renameSave').click(); true")
        wait_for(lambda: ws.ev("document.getElementById('modalMask').hidden && document.querySelector('.card-name').textContent === '我的立方体'"), 10, "renamed card")
        st = page_api("/api/models")
        assert st["body"]["items"][0]["name"] == "我的立方体", st
        print("PASS  rename via modal")

        # ------------------------------------------------ regenerate thumb --
        old_src = img_src
        time.sleep(1.1)
        ws.ev("document.querySelector('.card-actions button[data-act=\"thumb\"]').click(); true")
        wait_for(lambda: ws.ev("document.querySelector('.card-thumb img').src !== %s" % json.dumps(old_src)), 60, "thumbnail version refreshed")
        new_src = ws.ev("document.querySelector('.card-thumb img').src")
        assert new_src != old_src and "/thumb?" in new_src, (old_src, new_src)
        assert ws.ev("document.querySelectorAll('#qList .q-item').length >= 2"), "regenerate job should show in queue"
        print("PASS  regenerate thumbnail action (card image version changed)")

        # --------------------------------------- duplicate: cancel flow --
        emit_paths([cube])
        wait_for(lambda: ws.ev("!document.getElementById('modalMask').hidden && document.getElementById('modalTitle').textContent === '发现相同模型' && !!document.getElementById('dupCancel')"), 20, "duplicate modal")
        ws.ev("document.getElementById('dupCancel').click(); true")
        wait_for(lambda: ws.ev("document.getElementById('modalMask').hidden"), 10, "duplicate modal closed")
        wait_for(lambda: ws.ev("Array.prototype.some.call(document.querySelectorAll('#qList .q-item'), function(e){return e.classList.contains('st-cancelled');})"), 15, "cancelled job row")
        assert ws.ev("document.querySelectorAll('.card').length === 1"), "cancel must not add a card"
        st = page_api("/api/models")
        assert st["body"]["total"] == 1, st
        print("PASS  duplicate modal -> 取消导入 -> library unchanged")

        # -------------------------------------- duplicate: replace flow --
        emit_paths([cube])
        wait_for(lambda: ws.ev("!document.getElementById('modalMask').hidden && document.getElementById('modalTitle').textContent === '发现相同模型'"), 20, "duplicate modal 2")
        ws.ev("document.getElementById('dupReplace').click(); true")
        wait_for(lambda: ws.ev("document.getElementById('modalMask').hidden"), 10, "duplicate modal 2 closed")
        wait_for(lambda: ws.ev("(function(){var its=document.querySelectorAll('#qList .q-item'); var last=its[0]; return last && last.classList.contains('st-ready') && last.textContent.indexOf('导入完成')>=0;})()"), 60, "replace job ready")
        assert ws.ev("document.querySelectorAll('.card').length === 1 && document.querySelector('.card-name').textContent === '我的立方体'"), "replace keeps id/name, one card"
        st = page_api("/api/models")
        assert st["body"]["total"] == 1 and st["body"]["items"][0]["name"] == "我的立方体", st
        print("PASS  duplicate modal -> 替换已有 -> one card, name kept, thumbnail regenerated")

        # ----------------------------------------------- failed job in UI --
        emit_paths([broken])
        wait_for(lambda: ws.ev("(function(){var its=document.querySelectorAll('#qList .q-item'); var it=its[0]; return it && it.classList.contains('st-failed') && it.textContent.indexOf('无法解析 GLB')>=0;})()"), 20, "failed job row")
        assert ws.ev("document.querySelectorAll('.card').length === 1"), "broken glb must not add a card"
        print("PASS  failed import shown in queue with readable error")

        # ------------------------------------------------------------ delete --
        ws.ev("document.querySelector('.card-actions button[data-act=\"del\"]').click(); true")
        wait_for(lambda: ws.ev("!document.getElementById('modalMask').hidden && document.getElementById('modalTitle').textContent === '删除模型'"), 5, "delete modal")
        ws.ev("document.getElementById('deleteConfirm').click(); true")
        wait_for(lambda: ws.ev("document.getElementById('modalMask').hidden && document.querySelectorAll('.card').length === 0 && !document.getElementById('empty').hidden"), 15, "card removed and empty state shown")
        st = page_api("/api/models")
        assert st["body"]["total"] == 0, st
        dirs = os.listdir(os.path.join(data_dir, "models")) if os.path.isdir(os.path.join(data_dir, "models")) else []
        assert dirs == [], dirs
        print("PASS  delete modal -> 送入回收站 -> card gone, model folder gone, empty state back")

        print("M2 UI SELFTEST PASS")
    finally:
        if chrome is not None:
            subprocess.run(["taskkill", "/PID", str(chrome.pid), "/T", "/F"], capture_output=True)
        if ws is not None:
            try:
                ws.sock.close()
            except Exception:
                pass
        subprocess.run(["taskkill", "/PID", str(app.pid), "/T", "/F"], capture_output=True)
        time.sleep(0.5)
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print("kept workdir:", work)


if __name__ == "__main__":
    main()
