"""Seed the Preview_June demo model into publish/data so the library page has
something to show before the import milestone exists.

Usage:
  python tests/seed_sample.py [--data publish\\data]
"""
import argparse
import json
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(ROOT, "publish", "data"))
    args = ap.parse_args()

    data = os.path.abspath(args.data)
    models = os.path.join(data, "models")
    os.makedirs(models, exist_ok=True)

    sample_src = os.path.join(ROOT, "data", "tmp", "sample.glb")
    thumb_src = os.path.join(ROOT, "docs", "m0-thumb.png")
    if not os.path.isfile(sample_src):
        raise SystemExit("fixture missing: " + sample_src)

    model_id = "20261220-150231-a3f9"
    model_dir = os.path.join(models, model_id)
    os.makedirs(model_dir, exist_ok=True)
    shutil.copyfile(sample_src, os.path.join(model_dir, "model.glb"))

    record = {
        "version": 1,
        "id": model_id,
        "name": "Preview_June",
        "sourceType": "p2c",
        "sourceFile": "Preview_June.assetbundle",
        "importedAt": "2026-12-20T15:02:31+08:00",
        "glb": {
            "file": "model.glb",
            "bytes": os.path.getsize(sample_src),
            "sha256": "",
            "vertices": 444802,
            "triangles": 455168,
            "meshes": 45,
            "materials": 45,
        },
        "thumbnail": None,
    }
    if os.path.isfile(thumb_src):
        shutil.copyfile(thumb_src, os.path.join(model_dir, "thumbnail.png"))
        record["thumbnail"] = {
            "file": "thumbnail.png", "width": 720, "height": 900,
            "generatedAt": "2026-12-20T15:02:42+08:00",
        }
    with open(os.path.join(model_dir, "model.json"), "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)

    print("seeded:", model_id, "under", models)


if __name__ == "__main__":
    main()
