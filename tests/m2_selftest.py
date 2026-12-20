"""M2 self-test for ModelBrowser (isolated temp copy of publish/).

Covers:
  * GLB import queue: stats, sha256, model.json, auto thumbnail (720x900 PNG)
  * invalid files / unsupported types rejected with readable errors
  * duplicate hash -> pause -> cancel / replace (keeps id, name, lighting; regenerates thumbnail)
  * rename API, regenerate thumbnail API, delete to Recycle Bin
  * auth on import endpoints

Usage:
  python tests/m2_selftest.py [--exe publish\\ModelBrowser.exe] [--keep]
"""
import argparse
import hashlib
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
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(url, method="GET", token=None, body=None, timeout=30):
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


def png_size(data):
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return 0, 0
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def make_cube_glb(size=0.5, color=(0.36, 0.56, 0.92, 1.0), name="Cube"):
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
        "asset": {"version": "2.0", "generator": "M2 test"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"name": name, "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "materials": [{"name": name + "Mat", "pbrMetallicRoughness": {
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
            time.sleep(0.3)
        raise AssertionError("timeout waiting for %s: %s" % (what, last))

    def import_paths(self, paths, conflict=None):
        body = {"paths": paths}
        if conflict:
            body["conflict"] = conflict
        st, res = self.req("/api/import/paths", "POST", body)
        assert st == 200 and isinstance(res, dict) and isinstance(res.get("jobs"), list), (st, res)
        return res["jobs"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=os.path.join(ROOT, "publish", "ModelBrowser.exe"))
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    exe_src = os.path.abspath(args.exe)
    pub = os.path.dirname(exe_src)
    sample = os.path.join(ROOT, "data", "tmp", "sample.glb")
    assert os.path.isfile(exe_src), exe_src
    assert os.path.isdir(os.path.join(pub, "web")), "publish/web missing"
    assert os.path.isfile(sample), "fixture sample.glb missing"

    work = os.path.join(tempfile.gettempdir(), "mb_m2_test")
    if os.path.isdir(work):
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    exe = os.path.join(work, "ModelBrowser.exe")
    shutil.copyfile(exe_src, exe)
    shutil.copytree(os.path.join(pub, "web"), os.path.join(work, "web"))

    fix = os.path.join(work, "fixtures")
    os.makedirs(fix)
    cube1 = os.path.join(fix, "CubeOne.glb")
    cube2 = os.path.join(fix, "CubeTwo.glb")
    bad = os.path.join(fix, "Broken.glb")
    notes = os.path.join(fix, "notes.txt")
    missing = os.path.join(fix, "Missing.glb")
    sample_copy = os.path.join(fix, "Preview_June.glb")
    cube1_bytes = make_cube_glb(0.5, (0.36, 0.56, 0.92, 1.0), "CubeOne")
    cube2_bytes = make_cube_glb(0.75, (0.9, 0.45, 0.2, 1.0), "CubeTwo")
    open(cube1, "wb").write(cube1_bytes)
    open(cube2, "wb").write(cube2_bytes)
    open(bad, "wb").write(b"this is not a glb file at all" * 4)
    open(notes, "w", encoding="utf-8").write("hello")
    shutil.copyfile(sample, sample_copy)
    sha1 = hashlib.sha256(cube1_bytes).hexdigest()
    sha2 = hashlib.sha256(cube2_bytes).hexdigest()
    models_dir = os.path.join(work, "data", "models")

    app = App(work, exe)
    try:
        app.launch()
        print("PASS  shell launched")

        # ---------------------------------------------------------- auth --
        st, _ = app.req("/api/import/paths", "POST", {"paths": [cube1]}, token=False)
        assert st == 401, st
        st, _ = app.req("/api/import/jobs", token=False)
        assert st == 401, st
        st, h = app.req("/api/health")
        assert st == 200 and h.get("stage") == "M3" and h.get("modelCount") == 0, h
        st, _ = app.req("/api/import/paths", "POST", {"paths": []})
        assert st == 400, st
        st, _ = app.req("/api/import/paths", "POST", "{bad")
        assert st == 400, st
        st, _ = app.req("/api/import/jobs/deadbeef/resolve", "POST", {"action": "replace"})
        assert st == 404, st
        print("PASS  import endpoints require token, bad payloads rejected")

        # ------------------------------------------ batch import + errors --
        batch = app.import_paths([missing, notes, bad, cube1, cube2])
        assert len(batch) == 5, batch
        by_name = {j["fileName"]: j for j in batch}
        assert by_name["Missing.glb"]["status"] == "failed" and "不存在" in by_name["Missing.glb"]["error"], by_name["Missing.glb"]
        assert by_name["notes.txt"]["status"] == "failed" and "不支持" in by_name["notes.txt"]["error"], by_name["notes.txt"]
        assert by_name["Broken.glb"]["error"] is None, "broken glb is validated by the worker"
        j1, j2, jb = by_name["CubeOne.glb"]["id"], by_name["CubeTwo.glb"]["id"], by_name["Broken.glb"]["id"]

        jb_done = app.wait_job(jb, lambda j: j["status"] == "failed", 30, "Broken.glb failed")
        assert "无法解析 GLB" in jb_done["error"], jb_done
        j1_done = app.wait_job(j1, lambda j: j["status"] in ("ready", "failed"), 120, "CubeOne ready")
        assert j1_done["status"] == "ready" and not j1_done.get("warning"), j1_done
        assert j1_done["modelId"] and j1_done["fileName"] == "CubeOne.glb", j1_done
        j2_done = app.wait_job(j2, lambda j: j["status"] in ("ready", "failed"), 120, "CubeTwo ready")
        assert j2_done["status"] == "ready" and j2_done["modelId"], j2_done
        assert j1_done["modelId"] != j2_done["modelId"]
        jobs_res = app.jobs()
        assert jobs_res["active"] == 0, jobs_res
        print("PASS  batch import: 2 GLB ready, invalid files failed with readable errors")

        # -------------------------------------- model metadata + thumbnails --
        st, res = app.req("/api/models")
        assert st == 200 and res["total"] == 2 and res["counts"]["glb"] == 2, res
        models = {m["name"]: m for m in res["items"]}
        assert set(models.keys()) == {"CubeOne", "CubeTwo"}, list(models.keys())
        m1, m2 = models["CubeOne"], models["CubeTwo"]
        assert m1["id"] == j1_done["modelId"] and m2["id"] == j2_done["modelId"]
        for m, sha, raw, fname in ((m1, sha1, cube1_bytes, "CubeOne.glb"), (m2, sha2, cube2_bytes, "CubeTwo.glb")):
            g = m["glb"]
            assert m["sourceType"] == "glb" and m["sourceFile"] == fname, m
            assert g["vertices"] == 8 and g["triangles"] == 12 and g["meshes"] == 1 and g["materials"] == 1, g
            assert g["bytes"] == len(raw) and g["sha256"] == sha, g
            assert m["hasThumbnail"] is True and m["thumbVersion"] > 0, m
            th = m.get("thumbnail") or {}
            assert th.get("width") == 720 and th.get("height") == 900 and th.get("generatedAt"), m
            # model.glb identical to source
            st, glb = app.req("/api/models/%s/file/model.glb" % m["id"], timeout=60)
            assert st == 200 and glb == raw, (st, len(glb) if isinstance(glb, bytes) else glb)
            st, png = app.req("/api/models/%s/thumb" % m["id"], timeout=30)
            assert st == 200 and png_size(png) == (720, 900) and len(png) > 5000, (st, png_size(png), len(png))
            # on-disk record
            rec = json.load(open(os.path.join(models_dir, m["id"], "model.json"), encoding="utf-8"))
            assert rec["glb"]["sha256"] == sha and rec["thumbnail"]["width"] == 720, rec
            assert os.path.isfile(os.path.join(models_dir, m["id"], "thumbnail.png"))
        print("PASS  GLB stats/sha256/model.json + auto thumbnails 720x900")

        # ------------------------------------------------ rename + search --
        st, renamed = app.req("/api/models/%s/rename" % m1["id"], "POST", {"name": "第一个立方体"})
        assert st == 200 and renamed["name"] == "第一个立方体", (st, renamed)
        st, res = app.req("/api/models?q=" + urllib.parse.quote("立方体"))
        assert [x["id"] for x in res["items"]] == [m1["id"]], res["items"]
        st, err = app.req("/api/models/%s/rename" % m1["id"], "POST", {"name": "  "})
        assert st == 400, (st, err)
        print("PASS  rename + Chinese search")

        # ----------------------------------------- regenerate thumbnail API --
        old_gen = (models["CubeTwo"].get("thumbnail") or {}).get("generatedAt")
        time.sleep(1.1)
        st, job = app.req("/api/models/%s/thumbnail" % m2["id"], "POST")
        assert st == 200 and job["kind"] == "thumbnail" and job["status"] == "thumbnail" and job["modelId"] == m2["id"], job
        regen = app.wait_job(job["id"], lambda j: j["status"] in ("ready", "failed"), 90, "regenerate thumbnail")
        assert regen["status"] == "ready" and not regen.get("warning") and not regen.get("error"), regen
        st, res = app.req("/api/models")
        m2b = [x for x in res["items"] if x["id"] == m2["id"]][0]
        new_gen = (m2b.get("thumbnail") or {}).get("generatedAt")
        assert new_gen and new_gen > old_gen, (old_gen, new_gen)
        st, png = app.req("/api/models/%s/thumb" % m2["id"])
        assert st == 200 and png_size(png) == (720, 900), (st, png_size(png))
        print("PASS  regenerate thumbnail job updates model.json + PNG")

        # ------------------------------------------ duplicate: cancel flow --
        big = app.import_paths([sample_copy])
        big_job = big[0]
        jbig = app.wait_job(big_job["id"], lambda j: j["status"] in ("ready", "failed"), 180, "Preview_June import")
        assert jbig["status"] == "ready" and jbig["modelId"], jbig
        big_id = jbig["modelId"]
        st, res = app.req("/api/models")
        assert res["total"] == 3, res["total"]
        mbig = [x for x in res["items"] if x["id"] == big_id][0]
        assert mbig["name"] == "Preview_June" and mbig["hasThumbnail"], mbig
        old_big_gen = mbig["thumbnail"]["generatedAt"]

        custom = {
            "version": 1,
            "lights": [
                {"id": "key", "m": 1.3, "c": "#ffaa33"},
                {"id": "fill", "m": 0.9, "c": "#22cc88"},
                {"id": "rim", "m": 1.1, "c": "#4455ff"},
                {"id": "top", "m": 0.8, "c": "#ffe0b0"},
            ],
            "ambient": 1.15, "exposure": 1.05,
        }
        st, st_light = app.req("/api/models/%s/lighting" % big_id, "PUT", custom)
        assert st == 200 and st_light["source"] == "model" and st_light["hasModel"], st_light
        lighting_path = os.path.join(models_dir, big_id, "lighting.json")
        lighting_bytes = open(lighting_path, "rb").read()

        dup2 = app.import_paths([sample_copy])[0]
        dup_job = app.wait_job(dup2["id"], lambda j: j["status"] in ("duplicate", "failed", "ready"), 60, "duplicate detection")
        assert dup_job["status"] == "duplicate", dup_job
        assert dup_job["duplicate"]["modelId"] == big_id and dup_job["duplicate"]["modelName"] == "Preview_June", dup_job
        assert dup_job.get("modelId") is None, dup_job
        st, res = app.req("/api/models")
        assert res["total"] == 3, "duplicate must not add a model before resolving"

        st, cancelled = app.req("/api/import/jobs/%s/resolve" % dup2["id"], "POST", {"action": "cancel"})
        assert st == 200 and cancelled["status"] == "cancelled", (st, cancelled)
        assert "取消" in cancelled["error"] and "Preview_June" in cancelled["error"], cancelled
        st, res = app.req("/api/models")
        assert res["total"] == 3, res["total"]
        print("PASS  duplicate detected -> paused -> cancel leaves library untouched")

        # ----------------------------------------- duplicate: replace flow --
        dup3 = app.import_paths([sample_copy])[0]
        dup3_job = app.wait_job(dup3["id"], lambda j: j["status"] in ("duplicate", "failed"), 60, "duplicate detection 2")
        assert dup3_job["status"] == "duplicate" and dup3_job["duplicate"]["modelId"] == big_id, dup3_job
        st, err = app.req("/api/import/jobs/%s/resolve" % dup3["id"], "POST", {"action": "nonsense"})
        assert st == 400, (st, err)
        st, rep = app.req("/api/import/jobs/%s/resolve" % dup3["id"], "POST", {"action": "replace"})
        assert st == 200 and rep["status"] == "queued", (st, rep)
        rep_done = app.wait_job(dup3["id"], lambda j: j["status"] in ("ready", "failed"), 180, "replace flow")
        assert rep_done["status"] == "ready" and rep_done["modelId"] == big_id, rep_done
        assert not rep_done.get("warning") and not rep_done.get("error"), rep_done
        st, res = app.req("/api/models")
        assert res["total"] == 3, ("replace must keep one entry", res["total"])
        ids = [x["id"] for x in res["items"]]
        assert ids.count(big_id) == 1, ids
        mbig2 = [x for x in res["items"] if x["id"] == big_id][0]
        assert mbig2["name"] == "Preview_June" and mbig2["sourceFile"] == "Preview_June.glb", mbig2
        assert mbig2["glb"]["bytes"] == os.path.getsize(sample) and mbig2["glb"]["sha256"], mbig2["glb"]
        assert mbig2["thumbnail"]["generatedAt"] > old_big_gen, (old_big_gen, mbig2["thumbnail"]["generatedAt"])
        assert mbig2["hasThumbnail"] is True
        assert open(lighting_path, "rb").read() == lighting_bytes, "model lighting.json must be preserved on replace"
        st, lstate = app.req("/api/models/%s/lighting" % big_id)
        assert lstate["source"] == "model" and lstate["config"]["ambient"] == 1.15, lstate
        print("PASS  duplicate -> replace keeps id/name/lighting, regenerates thumbnail")

        # --------------------------------------------------- delete to bin --
        victim = m2["id"]
        victim_dir = os.path.join(models_dir, victim)
        assert os.path.isdir(victim_dir)
        st, res = app.req("/api/models/%s" % victim, "DELETE")
        assert st == 200 and res.get("ok") is True and res.get("id") == victim, (st, res)
        assert not os.path.exists(victim_dir), "model folder should leave data\\models (moved to Recycle Bin)"
        st, res = app.req("/api/models")
        assert res["total"] == 2 and victim not in [x["id"] for x in res["items"]], res["total"]
        st, _ = app.req("/api/models/%s" % victim)
        assert st == 404, st
        st, _ = app.req("/api/models/%s" % victim, "DELETE")
        assert st == 404, st
        st, _ = app.req("/api/models/%s/thumb" % victim)
        assert st == 404, st
        print("PASS  delete moves model folder to Recycle Bin, list/detail/thumb cleaned")

        print("M2 SELFTEST PASS")
    finally:
        app.close()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print("kept workdir:", work)


if __name__ == "__main__":
    main()
