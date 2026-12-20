"""M3 self-test for ModelBrowser (isolated temp copy of publish/).

Covers:
  * /api/settings GET defaults + detected Python/browser + POST validation/persistence
  * .assetbundle validation (missing .p2c folder), .p2c folder pairing
  * real PersonToCUAMotion export -> converting (progress) -> importing -> thumbnail -> ready
  * duplicate with conversion output -> cancel (temp cleanup) / replace (keeps id & lighting)
  * cancel a running conversion (kills python, cleans temp), retry -> ready
  * restart persistence of settings (isolated MODELBROWSER_SETTINGS path)

Usage:
  python tests/m3_selftest.py [--exe publish\\ModelBrowser.exe] [--keep]
      [--export C:\\path\\Preview_June.assetbundle]
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DEFAULT_EXPORT = r"C:\Users\wekine\Desktop\Preview_June\Preview_June.assetbundle"


def http(url, method="GET", token=None, body=None, timeout=30):
    data = None
    headers = {}
    if token:
        headers["X-MB-Token"] = token
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = body
        if not headers.get("Content-Type"):
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def jbody(raw):
    return json.loads(raw.decode("utf-8"))


class App:
    def __init__(self, work, exe, env):
        self.work = work
        self.exe = exe
        self.env = env
        self.data = os.path.join(work, "data")
        self.proc = None
        self.base = None
        self.token = None
        self.log = os.path.join(self.data, "logs", "shell.log")

    def launch(self):
        offset = os.path.getsize(self.log) if os.path.isfile(self.log) else 0
        self.proc = subprocess.Popen([self.exe, "--data=" + self.data], cwd=self.work, env=self.env)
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
            raise AssertionError("local server did not start within 45s")
        if not ready:
            raise AssertionError("page did not become ready within 45s")
        self.base = "http://127.0.0.1:%d" % port
        st, html = http(self.base + "/")
        m = re.search(r'window\.__MB_TOKEN__="([0-9a-f]+)"', html.decode("utf-8", "replace"))
        assert m, "token not injected"
        self.token = m.group(1)
        return self.base

    def close(self):
        if self.proc is not None:
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
            try:
                self.proc.wait(timeout=8)
            except Exception:
                pass
            self.proc = None
        time.sleep(0.4)

    def req(self, path, method="GET", body=None, token=True, timeout=30):
        st, raw = http(self.base + path, method=method, token=self.token if token else None,
                       body=body, timeout=timeout)
        j = None
        if raw[:1] in (b"{", b"["):
            try:
                j = jbody(raw)
            except Exception:
                j = None
        return st, j if j is not None else raw

    def jobs(self):
        st, res = self.req("/api/import/jobs")
        assert st == 200, (st, res)
        return res

    def find_job(self, job_id):
        for j in self.jobs()["jobs"]:
            if j["id"] == job_id:
                return j
        return None

    def wait_job(self, job_id, pred, timeout, what):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            last = self.find_job(job_id)
            if last and pred(last):
                return last
            time.sleep(0.25)
        raise AssertionError("timeout waiting for %s: %s" % (what, last))

    def import_paths(self, paths, conflict=None):
        body = {"paths": paths}
        if conflict:
            body["conflict"] = conflict
        st, res = self.req("/api/import/paths", "POST", body)
        assert st == 200 and isinstance(res, dict) and isinstance(res.get("jobs"), list), (st, res)
        return res["jobs"]

    def models(self):
        st, res = self.req("/api/models")
        assert st == 200, (st, res)
        return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=os.path.join(ROOT, "publish", "ModelBrowser.exe"))
    ap.add_argument("--export", default=DEFAULT_EXPORT)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    exe_src = os.path.abspath(args.exe)
    pub = os.path.dirname(exe_src)
    export = os.path.abspath(args.export)
    assert os.path.isfile(exe_src), exe_src
    assert os.path.isdir(os.path.join(pub, "web")), "publish/web missing"
    assert os.path.isdir(os.path.join(pub, "scripts")), "publish/scripts missing"
    assert os.path.isfile(export), "test export missing: " + export
    assert os.path.isfile(export + ".p2c/" + "snapshot.p2cn"), "test export .p2c snapshot missing"
    base_name = os.path.basename(export)
    stem = base_name[:-len(".assetbundle")] if base_name.lower().endswith(".assetbundle") else base_name

    work = os.path.join(tempfile.gettempdir(), "mb_m3_test")
    if os.path.isdir(work):
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    exe = os.path.join(work, "ModelBrowser.exe")
    shutil.copyfile(exe_src, exe)
    shutil.copytree(os.path.join(pub, "web"), os.path.join(work, "web"))
    shutil.copytree(os.path.join(pub, "scripts"), os.path.join(work, "scripts"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    settings_file = os.path.join(work, "settings.json")
    env = os.environ.copy()
    env["MODELBROWSER_SETTINGS"] = settings_file
    data = os.path.join(work, "data")
    tmp_dir = os.path.join(data, "tmp")
    logs_dir = os.path.join(data, "logs")

    fix = os.path.join(work, "fixtures")
    os.makedirs(fix)

    app = App(work, exe, env)
    try:
        app.launch()
        st, h = app.req("/api/health")
        assert st == 200 and h.get("stage") == "M3" and h.get("version") == "0.4.10", h
        print("PASS  health stage=M3 version=0.4.10")

        # ------------------------------------------------------- settings GET --
        st, s = app.req("/api/settings")
        assert st == 200, (st, s)
        cfg = s["settings"]
        assert cfg["hairDensity"] == 10 and cfg["hairPoints"] == 48 and cfg["hairWidth"] == 0, cfg
        assert cfg["mirrorX"] is True and cfg["texFlip"] is True and cfg["smoothEdges"] is True, cfg
        assert cfg["convertIdleTimeoutSec"] == 300 and cfg["convertMaxTimeoutSec"] == 900, cfg
        assert s["settingsPath"] == settings_file, s["settingsPath"]
        assert os.path.normcase(s["dataRoot"]) == os.path.normcase(data), (s["dataRoot"], data)
        assert s["dataRootPending"] == "", s
        assert s["detected"]["python"] and os.path.isfile(s["detected"]["python"]), s["detected"]
        assert s["detected"]["browser"] and os.path.isfile(s["detected"]["browser"]), s["detected"]
        print("PASS  settings defaults, detected python=%s browser=%s" % (
            os.path.basename(s["detected"]["python"]), os.path.basename(s["detected"]["browser"])))

        # ------------------------------------------------ settings POST/validate --
        st, res = app.req("/api/settings", "POST", {
            "hairDensity": 6, "hairPoints": 12, "hairWidth": 0.6,
            "mirrorX": False, "texFlip": True, "smoothEdges": False,
            "convertIdleTimeoutSec": 90, "convertMaxTimeoutSec": 240,
        })
        assert st == 200, (st, res)
        cfg2 = res["settings"]
        assert cfg2["hairDensity"] == 6 and cfg2["hairPoints"] == 12 and abs(cfg2["hairWidth"] - 0.6) < 1e-9, cfg2
        assert cfg2["mirrorX"] is False and cfg2["smoothEdges"] is False, cfg2
        assert cfg2["convertIdleTimeoutSec"] == 90 and cfg2["convertMaxTimeoutSec"] == 240, cfg2
        assert os.path.isfile(settings_file), "settings file not written"
        disk = json.load(open(settings_file, encoding="utf-8"))
        assert disk["hairDensity"] == 6 and disk["hairPoints"] == 12 and disk["mirrorX"] is False, disk
        assert disk["smoothEdges"] is False, disk
        for bad, frag in [
            ({"hairDensity": 99}, "hairDensity"),
            ({"hairPoints": 2}, "hairPoints"),
            ({"hairWidth": 9}, "hairWidth"),
            ({"convertIdleTimeoutSec": 5}, "convertIdleTimeoutSec"),
            ({"convertMaxTimeoutSec": 7201}, "convertMaxTimeoutSec"),
            ({"convertIdleTimeoutSec": 500, "convertMaxTimeoutSec": 120}, "最长时限"),
            ({"dataDir": "relative\\path"}, "完整路径"),
            ({"pythonPath": os.path.join(fix, "nope.exe")}, "Python"),
            ({"browserPath": os.path.join(fix, "nope.exe")}, "浏览器"),
            ({"hairDensity": "abc"}, "hairDensity"),
            ({"mirrorX": "yes"}, "mirrorX"),
            ({"smoothEdges": "yes"}, "smoothEdges"),
        ]:
            st, err = app.req("/api/settings", "POST", bad)
            assert st == 400 and frag in (err or {}).get("error", ""), (bad, st, err)
        st, err = app.req("/api/settings", "POST", "{not json")
        assert st == 400 and "JSON" in (err or {}).get("error", ""), (st, err)
        st, _ = app.req("/api/settings", "POST", {"hairDensity": 8}, token=False)
        assert st == 401, st
        print("PASS  settings POST persists to disk, 12 invalid payloads -> 400, auth enforced")

        # dataDir pending flag (does not move this session)
        alt = os.path.join(work, "altdata")
        st, res = app.req("/api/settings", "POST", {"dataDir": alt})
        assert st == 200 and os.path.normcase(res["dataRootPending"]) == os.path.normcase(alt), res
        assert os.path.normcase(res["dataRoot"]) == os.path.normcase(data), res
        print("PASS  dataDir change reports pending (restart required)")

        # reset switches back to defaults for the real conversion
        st, res = app.req("/api/settings", "POST", {
            "dataDir": "", "pythonPath": "", "browserPath": "",
            "hairDensity": 10, "hairPoints": 48, "hairWidth": 0,
            "mirrorX": True, "texFlip": True, "smoothEdges": True,
            "convertIdleTimeoutSec": 300, "convertMaxTimeoutSec": 900,
        })
        assert st == 200 and res["dataRootPending"] == "", res

        # ---------------------------------------------- validation: bad inputs --
        no_snap = os.path.join(fix, "NoSnap.assetbundle")
        open(no_snap, "wb").write(b"fake")
        jobs = app.import_paths([no_snap])
        assert jobs[0]["status"] == "failed" and "导出文件夹" in jobs[0]["error"], jobs[0]
        lonely_dir = os.path.join(fix, "Lonely.assetbundle.p2c")
        os.makedirs(lonely_dir)
        open(os.path.join(lonely_dir, "snapshot.p2cn"), "wb").write(b"x")
        jobs = app.import_paths([lonely_dir])
        assert jobs[0]["status"] == "failed" and "同名" in jobs[0]["error"], jobs[0]
        print("PASS  .assetbundle without .p2c and lone .p2c folder fail with clear errors")

        # missing converter script -> clear failure (rename temporarily)
        script = os.path.join(work, "scripts", "p2c_to_obj.py")
        script_bak = script + ".bak"
        os.rename(script, script_bak)
        try:
            job = app.import_paths([export])[0]
            j = app.wait_job(job["id"], lambda x: x["status"] == "failed", 15, "missing script failure")
            assert "转换脚本" in j["error"], j
            tmp_job = os.path.join(tmp_dir, "job-" + job["id"])
            assert not os.path.exists(tmp_job), "temp dir left after failure: " + tmp_job
            print("PASS  missing conversion script -> failed '%s'" % j["error"])
        finally:
            os.rename(script_bak, script)

        # -------------------------------------------- real export: full import --
        t0 = time.time()
        job = app.import_paths([export])[0]
        assert job["status"] in ("queued", "converting"), job
        job_id = job["id"]
        seen_progress = 0
        seen_importing = False
        end = time.time() + 240
        final = None
        while time.time() < end:
            j = app.find_job(job_id)
            assert j is not None, "job disappeared"
            if j["status"] == "converting" and j.get("progress"):
                seen_progress = max(seen_progress, j["progress"].get("done") or 0)
                if (j["progress"].get("done") or 0) >= 1:
                    assert (j["progress"].get("total") or 0) >= 1, j["progress"]
            if j["status"] == "importing":
                seen_importing = True
            if j["status"] in ("ready", "failed", "cancelled", "duplicate"):
                final = j
                break
            time.sleep(0.25)
        assert final and final["status"] == "ready", final
        assert final.get("error") in (None, "") and final.get("warning") in (None, ""), final
        assert seen_progress >= 1, seen_progress
        model_id = final["modelId"]
        assert model_id, final
        assert not os.path.exists(os.path.join(tmp_dir, "job-" + job_id)), "job temp dir not cleaned"
        log_file = os.path.join(logs_dir, "convert-" + job_id + ".log")
        assert os.path.isfile(log_file), "convert log missing"
        log_text = open(log_file, encoding="utf-8", errors="replace").read()
        assert "exit=0" in log_text and "success=True" in log_text, log_text[-300:]
        print("PASS  real export converted in %.1fs: progress=%d events, statuses -> ready, temp cleaned" % (
            time.time() - t0, seen_progress))

        mdir = os.path.join(data, "models", model_id)
        rec = json.load(open(os.path.join(mdir, "model.json"), encoding="utf-8"))
        assert rec["sourceType"] == "p2c", rec
        assert rec["sourceFile"] == base_name, rec
        assert rec["name"] == stem, rec
        assert rec["glb"]["triangles"] > 400000 and rec["glb"]["bytes"] > 30 * 1048576, rec["glb"]
        assert re.fullmatch(r"[0-9a-f]{64}", rec["glb"]["sha256"]), rec["glb"]
        assert rec["thumbnail"] and rec["thumbnail"]["width"] == 720 and rec["thumbnail"]["height"] == 900, rec
        png = open(os.path.join(mdir, "thumbnail.png"), "rb").read(24)
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and int.from_bytes(png[16:20], "big") == 720, png[:24]
        st, glb_head = app.req("/api/models/%s/file/model.glb" % model_id)
        assert st == 200 and glb_head[:4] == b"glTF", (st, glb_head[:8])
        models = app.models()
        assert models["counts"]["p2c"] == 1 and models["counts"]["glb"] == 0, models["counts"]
        assert models["items"][0]["sourceType"] == "p2c" and models["items"][0]["hasThumbnail"], models["items"][0]
        print("PASS  model.json p2c name=%s tris=%d bytes=%d thumbnail 720x900 sha ok" % (
            rec["name"], rec["glb"]["triangles"], rec["glb"]["bytes"]))

        # ------------------------------------- terminal jobs reject cancel/retry --
        st, err = app.req("/api/import/jobs/%s/cancel" % job_id, "POST")
        assert st == 400 and "无法取消" in (err or {}).get("error", ""), (st, err)
        st, err = app.req("/api/import/jobs/%s/retry" % job_id, "POST")
        assert st == 400 and "重试" in (err or {}).get("error", ""), (st, err)
        st, err = app.req("/api/import/jobs/zzzzzzzz/cancel", "POST")
        assert st == 404, (st, err)
        st, _ = app.req("/api/import/jobs/%s/cancel" % job_id, "POST", token=False)
        assert st == 401, st

        # ------------------------------------ .p2c folder pairing (then cancel) --
        jobs = app.import_paths([export + ".p2c"])
        pj = jobs[0]
        assert pj["fileName"] == base_name and pj["status"] in ("queued", "converting"), pj
        st, cj = app.req("/api/import/jobs/%s/cancel" % pj["id"], "POST")
        assert st == 200, (st, cj)
        cj = app.wait_job(pj["id"], lambda x: x["status"] == "cancelled", 15, "folder cancel")
        assert not os.path.exists(os.path.join(tmp_dir, "job-" + pj["id"])), "temp left after folder cancel"
        assert app.models()["counts"]["all"] == 1, "cancelled folder import created a model"
        print("PASS  .p2c folder pairs with sibling .assetbundle; cancel cleans temp")

        # --------------------------- duplicate (p2c) -> cancel, then replace --
        st, res = app.req("/api/models/%s/lighting" % model_id, "PUT", {
            "lights": [
                {"id": "key", "m": 1.1, "c": "#fff0dc"},
                {"id": "fill", "m": 0.9, "c": "#b9d0ff"},
                {"id": "rim", "m": 0.8, "c": "#d8e5ff"},
                {"id": "top", "m": 0.7, "c": "#fff7ec"},
            ],
            "ambient": 0.8, "exposure": 0.88,
        })
        assert st == 200, (st, res)
        light_path = os.path.join(mdir, "lighting.json")
        light_bytes = open(light_path, "rb").read()

        jobs = app.import_paths([export])
        dupj = jobs[0]
        jd = app.wait_job(dupj["id"], lambda x: x["status"] == "duplicate", 240, "p2c duplicate pause")
        assert jd["duplicate"]["modelId"] == model_id and jd["duplicate"]["modelName"] == stem, jd
        st, cj = app.req("/api/import/jobs/%s/resolve" % dupj["id"], "POST", {"action": "cancel"})
        assert st == 200 and cj["status"] == "cancelled", (st, cj)
        assert not os.path.exists(os.path.join(tmp_dir, "job-" + dupj["id"])), "temp left after dup cancel"
        assert app.models()["counts"]["all"] == 1
        print("PASS  converted duplicate pauses, cancel keeps 1 model and cleans temp")

        # cancel a running conversion (with conflict=replace so retry continues as replace)
        jobs = app.import_paths([export], conflict="replace")
        rj = jobs[0]
        rjid = rj["id"]
        app.wait_job(rjid, lambda x: x["status"] == "converting" and x.get("progress") and
                     (x["progress"].get("done") or 0) >= 2, 60, "conversion progress >= 2")
        t_cancel = time.time()
        st, cj = app.req("/api/import/jobs/%s/cancel" % rjid, "POST")
        assert st == 200, (st, cj)
        cj = app.wait_job(rjid, lambda x: x["status"] == "cancelled", 15, "running cancel")
        assert time.time() - t_cancel < 10, "cancel took too long"
        assert cj.get("error") == "已取消", cj
        assert not os.path.exists(os.path.join(tmp_dir, "job-" + rjid)), "temp left after running cancel"
        assert app.models()["counts"]["all"] == 1
        print("PASS  running conversion cancelled in %.1fs, temp cleaned" % (time.time() - t_cancel))

        # retry cancelled job -> conversion runs again -> replaces existing (keeps id + lighting)
        st, rt = app.req("/api/import/jobs/%s/retry" % rjid, "POST")
        assert st == 200 and rt["status"] == "queued" and rt.get("error") in (None, ""), (st, rt)
        rfin = app.wait_job(rjid, lambda x: x["status"] in ("ready", "failed", "duplicate", "cancelled"),
                            240, "retry completion")
        assert rfin["status"] == "ready" and rfin["modelId"] == model_id, rfin
        assert open(light_path, "rb").read() == light_bytes, "lighting.json changed on replace"
        assert app.models()["counts"]["all"] == 1, "replace created extra model"
        assert not os.path.exists(os.path.join(tmp_dir, "job-" + rjid)), "temp left after retry ready"
        print("PASS  retry converted + replaced existing model (same id, lighting preserved)")

        # ----------------------------------------------- restart persistence --
        st, res = app.req("/api/settings", "POST", {"hairDensity": 8, "hairWidth": 0.5})
        assert st == 200 and res["settings"]["hairDensity"] == 8, res
        app.close()
        app.launch()
        st, s2 = app.req("/api/settings")
        assert st == 200 and s2["settings"]["hairDensity"] == 8 and abs(s2["settings"]["hairWidth"] - 0.5) < 1e-9, s2
        models = app.models()
        assert models["counts"]["p2c"] == 1 and models["items"][0]["id"] == model_id, models
        print("PASS  settings and p2c model persist across restart")

        print("ALL M3 SELFTESTS PASSED")
    finally:
        app.close()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print("kept work dir:", work)


if __name__ == "__main__":
    main()
