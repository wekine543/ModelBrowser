"""M3 UI self-test: settings modal and .assetbundle conversion queue in headless Chrome.

Checks through the real page (bridge stub path, CDP clicks/inputs):
  * settings modal shows detected Python/browser, saves to /api/settings + disk
  * invalid value shows inline error, reset restores defaults without saving, cancel keeps old
  * dragging a real .assetbundle shows converting row with label + determinate bar,
    then ready + VaM card with auto thumbnail
  * cancel button cancels a running conversion from the queue, retry button appears

Usage:
  python tests/m3_ui_selftest.py [--export PATH] [--shot main.png] [--shot-settings s.png] [--keep]
"""
import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m2_ui_selftest as m2
from m2_ui_selftest import OPENER, ROOT, WS, wait_for

DEFAULT_EXPORT = r"C:\Users\wekine\Desktop\Preview_June\Preview_June.assetbundle"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=os.path.join(ROOT, "publish", "ModelBrowser.exe"))
    ap.add_argument("--export", default=DEFAULT_EXPORT)
    ap.add_argument("--shot", default="")
    ap.add_argument("--shot-settings", default="")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    exe = os.path.abspath(args.exe)
    export = os.path.abspath(args.export)
    assert os.path.isfile(export) and os.path.isfile(export + ".p2c/snapshot.p2cn"), export
    work = os.path.join(tempfile.gettempdir(), "mb_m3_ui")
    if os.path.isdir(work):
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    data_dir = os.path.join(work, "data")
    settings_file = os.path.join(work, "settings.json")
    env = os.environ.copy()
    env["MODELBROWSER_SETTINGS"] = settings_file
    log = os.path.join(data_dir, "logs", "shell.log")

    app = subprocess.Popen([exe, "--data=" + data_dir], cwd=os.path.dirname(exe), env=env)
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
            if not m or "WEB_READY" not in t:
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
        debug_port = 9349
        chrome = subprocess.Popen([
            m2.CHROME, "--headless=new", "--no-proxy-server", "--disable-extensions", "--hide-scrollbars",
            "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
            "--force-device-scale-factor=1", "--no-first-run", "--no-default-browser-check",
            "--remote-debugging-port=%d" % debug_port, "--user-data-dir=" + prof,
            "--window-size=1280,1000", base + "/",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def page_ws():
            data = json.loads(OPENER.open("http://127.0.0.1:%d/json" % debug_port, timeout=5).read())
            for t in data:
                if t.get("type") == "page" and t.get("url", "").rstrip("/") == base.rstrip("/"):
                    return t["webSocketDebuggerUrl"]
            return None

        ws = WS(wait_for(page_ws, 30, "chrome page target"))
        ws.call("Page.enable")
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
        print("PASS  library page loaded with bridge stub")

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

        # ------------------------------------------------------- settings UI --
        ws.ev("document.getElementById('settingsBtn').click(); true")
        wait_for(lambda: ws.ev("!document.getElementById('modalMask').hidden && document.getElementById('modalTitle').textContent === '设置' && !!document.getElementById('setHairDensity')"), 10, "settings modal")
        vals = ws.ev("({hd:document.getElementById('setHairDensity').value, hp:document.getElementById('setHairPoints').value, hw:document.getElementById('setHairWidth').value, idle:document.getElementById('setIdleTimeout').value, sm:document.getElementById('setSmoothEdges').checked, det:document.getElementById('setPythonDetect').textContent, br:document.getElementById('setBrowserDetect').textContent, hint:document.getElementById('setDataHint').textContent})")
        assert vals["hd"] == "10" and vals["hp"] == "48" and vals["hw"] == "0" and vals["idle"] == "300" and vals["sm"] is True, vals
        assert "python.exe" in vals["det"] and "chrome" in vals["br"].lower(), vals
        assert os.path.join(work, "data") in vals["hint"] and settings_file in vals["hint"], vals
        print("PASS  settings modal shows defaults + detected paths")

        if args.shot_settings:
            shot = ws.call("Page.captureScreenshot", {"format": "png"})
            with open(args.shot_settings, "wb") as f:
                f.write(base64.b64decode(shot["data"]))
            print("saved settings screenshot", args.shot_settings)

        # invalid value first
        ws.ev("document.getElementById('setHairDensity').value = '99'; document.getElementById('settingsSave').click(); true")
        wait_for(lambda: ws.ev("document.getElementById('modalErr').textContent.indexOf('hairDensity') >= 0 || document.getElementById('modalErr').textContent.indexOf('超出范围') >= 0"), 10, "inline validation error")
        assert ws.ev("!document.getElementById('modalMask').hidden"), "modal should stay open on error"
        print("PASS  invalid setting shows inline error:", ws.ev("document.getElementById('modalErr').textContent"))

        # valid save
        ws.ev("document.getElementById('setHairDensity').value = '7'; document.getElementById('setHairPoints').value = '12'; document.getElementById('setHairWidth').value = '0.5'; document.getElementById('setSmoothEdges').checked = false; document.getElementById('settingsSave').click(); true")
        wait_for(lambda: ws.ev("document.getElementById('modalMask').hidden"), 10, "settings modal closed after save")
        st = page_api("/api/settings")
        cfg = st["body"]["settings"]
        assert st["status"] == 200 and cfg["hairDensity"] == 7 and cfg["hairPoints"] == 12 and abs(cfg["hairWidth"] - 0.5) < 1e-9, cfg
        assert cfg["smoothEdges"] is False, cfg
        disk = json.load(open(settings_file, encoding="utf-8"))
        assert disk["hairDensity"] == 7 and disk["hairPoints"] == 12 and abs(disk["hairWidth"] - 0.5) < 1e-9, disk
        assert disk["smoothEdges"] is False, disk
        assert ws.ev("document.getElementById('toast').textContent.indexOf('设置已保存') >= 0"), "save toast"
        print("PASS  settings saved from modal -> API + disk updated")

        # reset defaults only fills form; cancel keeps saved values
        ws.ev("document.getElementById('settingsBtn').click(); true")
        wait_for(lambda: ws.ev("!document.getElementById('modalMask').hidden && document.getElementById('setHairDensity').value === '7'"), 10, "settings modal reopened")
        ws.ev("document.getElementById('settingsReset').click(); true")
        assert ws.ev("document.getElementById('setHairDensity').value === '10' && document.getElementById('setHairPoints').value === '48' && document.getElementById('setSmoothEdges').checked === true && document.getElementById('setHairWidth').value === '0' && document.getElementById('setIdleTimeout').value === '300'"), "reset values"
        ws.ev("(function(){var bs=document.querySelectorAll('#modalFoot button'); for(var i=0;i<bs.length;i++){if(bs[i].textContent==='取消'){bs[i].click();return true;}} return false;})()")
        wait_for(lambda: ws.ev("document.getElementById('modalMask').hidden"), 5, "settings modal cancelled")
        st = page_api("/api/settings")
        assert st["body"]["settings"]["hairDensity"] == 7, "cancel/reset must not change saved settings"
        assert ws.ev("document.querySelector('.modal').style.width === ''"), "modal width reset"
        print("PASS  reset fills defaults without saving; cancel keeps saved settings")

        # --------------------------------------- real .assetbundle conversion --
        emit_paths([export])
        wait_for(lambda: ws.ev("!document.getElementById('queuePanel').hidden && !!document.querySelector('#qList .q-item.st-converting')"), 15, "converting row appears")
        wait_for(lambda: ws.ev("(function(){var it=document.querySelector('#qList .q-item.st-converting'); if(!it) return false; var lb=it.querySelector('.q-prog-label'); var cnt=it.querySelector('.q-prog-count'); return !!(lb && lb.textContent.length>0 && cnt && it.querySelector('.q-bar.det i.fill'));})()"), 30, "progress label + determinate bar")
        header = ws.ev("(function(){var it=document.querySelector('#qList .q-item.st-converting'); return {stage:it.querySelector('.q-stage').textContent, label:it.querySelector('.q-prog-label').textContent, count:it.querySelector('.q-prog-count').textContent, cancel:!!it.querySelector('button[data-act=\"cancel\"]')};})()")
        assert header["stage"] == "转换 GLB" and "%" in header["count"] and header["cancel"], header
        print("PASS  converting row shows stage/label/percent/cancel:", header["label"], "|", header["count"])

        wait_for(lambda: ws.ev("document.querySelectorAll('.card').length === 1 && !!document.querySelector('.card-thumb img') && !!document.querySelector('#qList .q-item.st-ready')"), 180, "p2c card ready with thumbnail")
        card = ws.ev("({name:document.querySelector('.card-name').textContent, meta:document.querySelector('.card-meta').textContent, badge:document.querySelector('.src-badge').textContent, src:document.querySelector('.card-thumb img').src})")
        tm = re.search(r"([\d,]+) 三角面", card["meta"])
        assert card["name"] == "Preview_June" and card["badge"] == "VaM" and tm and "MB" in card["meta"] and "/thumb?" in card["src"], card
        tris = int(tm.group(1).replace(",", ""))
        assert 200000 < tris < 400000, ("saved hair settings 7/12/0.5 should reduce triangles", tris)
        st = page_api("/api/models")
        assert st["body"]["counts"]["p2c"] == 1 and st["body"]["items"][0]["hasThumbnail"], st
        assert not ws.ev("!!document.querySelector('#qList .q-item.st-ready .q-actions')"), "ready row should not show cancel/retry"
        print("PASS  .assetbundle conversion -> ready + VaM card with thumbnail:", card["meta"].strip())

        if args.shot:
            time.sleep(0.8)  # let the thumbnail image paint
            shot = ws.call("Page.captureScreenshot", {"format": "png"})
            with open(args.shot, "wb") as f:
                f.write(base64.b64decode(shot["data"]))
            print("saved screenshot", args.shot)

        # --------------------------------------- cancel from queue, retry btn --
        emit_paths([export])
        wait_for(lambda: ws.ev("(function(){var it=document.querySelector('#qList .q-item'); return !!it && it.classList.contains('st-converting') && !!it.querySelector('button[data-act=\"cancel\"]');})()"), 20, "second conversion running")
        ws.ev("document.querySelector('#qList .q-item.st-converting button[data-act=\"cancel\"]').click(); true")
        wait_for(lambda: ws.ev("(function(){var it=document.querySelector('#qList .q-item'); return !!it && it.classList.contains('st-cancelled') && !!it.querySelector('button[data-act=\"retry\"]');})()"), 15, "cancelled row with retry button")
        assert ws.ev("document.querySelectorAll('.card').length === 1"), "cancelled conversion must not add a card"
        row = ws.ev("(function(){var it=document.querySelector('#qList .q-item.st-cancelled'); return {stage:it.querySelector('.q-stage').textContent, err:it.querySelector('.q-err') ? it.querySelector('.q-err').textContent : ''};})()")
        assert row["stage"] == "已取消" and "已取消" in row["err"] and not os.path.exists(os.path.join(data_dir, "tmp", "job-" + "x")), row
        time.sleep(0.5)
        leftovers = [d for d in os.listdir(os.path.join(data_dir, "tmp")) if d.startswith("job-")] if os.path.isdir(os.path.join(data_dir, "tmp")) else []
        assert leftovers == [], "job temp dirs left: %s" % leftovers
        print("PASS  cancel from queue -> cancelled row + retry button, temp cleaned")

        print("M3 UI SELFTEST PASS")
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
