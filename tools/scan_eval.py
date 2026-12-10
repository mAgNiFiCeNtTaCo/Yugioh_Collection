"""Measure the scanner's accuracy and write the numbers down.

    synthetic photos (made by tools/make_test_photos.py):
        .venv\\Scripts\\python.exe tools\\scan_eval.py --data DIR --synth PHOTOS [--run NAME] [--device cpu]
    the same run again with today's thresholds, without opening one photo (seconds):
        .venv\\Scripts\\python.exe tools\\scan_eval.py --data DIR --replay NAME
    the Whatnot scanner's real captures (read only, nothing is copied):
        .venv\\Scripts\\python.exe tools\\scan_eval.py --data DIR --whatnot WHATNOT_PROJECT\\data
    the owner's own photos with a truth list (the real test):
        .venv\\Scripts\\python.exe tools\\scan_eval.py --photos FOLDER --truth FOLDER\\truth.csv
    the cards already scanned and confirmed in the app, as their own truth list (no CSV to write):
        .venv\\Scripts\\python.exe tools\\scan_eval.py --from-collection
    compare embedding models on the synthetic photos (downloads models: ask first):
        .venv\\Scripts\\python.exe tools\\scan_eval.py --data DIR --synth PHOTOS --bakeoff

The truth CSV has a header line and one row per card:  photo,set_code,rarity,edition
(photo = file name inside FOLDER; several rows with the same photo for a photo of several cards; edition is
1st Edition, Unlimited or Limited; rarity may be left empty).

How it runs: one photo at a time, each photo's result is added to a file at once (run-NAME.jsonl), so a
stopped run keeps its numbers and the same command carries on where it stopped. It stops by itself after
--minutes or when it holds more than --max-gb of memory. The card database is opened read only. Nothing is
written into the data folder: results go to --store (default: a scan_eval folder beside the data folder,
or the photo folder for --photos). The numbers (no card names, no pictures) are saved there as
results-NAME.json and tables-NAME.md; specs/SCAN-ACCURACY.md is written by hand from those.
"""
from __future__ import annotations

import argparse
import csv
import gc
import json
import os
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ygocol import db, paths  # noqa: E402
from ygocol.scan import decide, detect, embed, intake, lookup, quality, verify  # noqa: E402
from ygocol.scan import pipeline as pipeline_mod  # noqa: E402
from ygocol.scan.pipeline import Pipeline  # noqa: E402

FOUND_IOU = 0.8
SINGLE = ("bare", "angle", "dark", "blur", "glare", "sleeve", "toploader", "upside_down", "foil", "colour")
SITUATION_WORDS = {
    "bare": "plain", "angle": "tilted", "dark": "dark", "blur": "blurred", "glare": "glare", "sleeve": "sleeve",
    "toploader": "toploader", "upside_down": "upside-down", "foil": "foil overlay", "colour": "colour shift",
    "binder": "binder page (9 cards)", "loose": "several loose cards",
}
COUNTS = ("found", "embed1", "embed5", "re1", "re5", "fin1", "fin5", "code_read", "code_ok", "code_wrong",
          "code_blank", "named", "named_wrong", "confident", "wrong_confident", "wrong_card_confident",
          "printing_ok", "edition_right", "edition_wrong", "edition_unknown", "edition_wrong_confident",
          "multi_code", "pic_printing_wrong", "code_fixed", "pic_printing_right_code_broke", "tip_any",
          "art_known", "art_ok")


def open_ro(path=None) -> sqlite3.Connection:
    """The card database, read only: this tool never changes a data folder's database."""
    target = Path(path) if path else paths.db_path()
    conn = sqlite3.connect("file:" + target.as_posix() + "?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def iou(a, b) -> float:
    a = detect.order_corners(np.asarray(a, np.float32))
    b = detect.order_corners(np.asarray(b, np.float32))
    try:
        inter, _ = cv2.intersectConvexConvex(a, b)
    except cv2.error:
        return 0.0
    union = cv2.contourArea(a) + cv2.contourArea(b) - inter
    return float(inter / union) if union > 0 else 0.0


def pct(n, d):
    return f"{n}/{d} ({100.0 * n / d:.1f}%)" if d else "0/0"


def memory_gb() -> float:
    try:
        import psutil
        return psutil.Process().memory_info().rss / 2 ** 30
    except Exception:
        return 0.0


def pick_device(wanted: str) -> str:
    """'cpu', 'cuda', or 'auto': the graphics card only when it has at least 1.5 GB free."""
    if wanted != "auto":
        return wanted
    try:
        import torch
        if torch.cuda.is_available():
            free, _total = torch.cuda.mem_get_info()
            if free >= 1.5 * 2 ** 30:
                return "cuda"
    except Exception:
        pass
    return "cpu"


# ---------------------------------------------------------------------------------------- synthetic photos

def _slim(card: dict) -> dict:
    """What is kept of one scanned card: the answer and everything the decision was made from."""
    d = card.get("debug", {})
    return {
        "candidates": [[c["card_id"], c["score"], c.get("source")] for c in card["candidates"]],
        "top_image": card["candidates"][0]["image_id"] if card["candidates"] else None,
        "set_code": card["set_code"], "passcode": card["passcode"], "edition": card["edition"],
        "printing_ids": card["printing_ids"][:6], "n_printings": len(card["printing_ids"]),
        "best": {k: card["best"][k] for k in ("card_id", "printing_id", "confident")},
        "why": card["best"]["why"], "hints": len(card["rarity_hints"]),
        "problems": d.get("problems", []), "embed_cards": d.get("embed_cards", []),
        "recheck_cards": d.get("recheck_cards", []), "raws": d.get("raws", []),
        "ranked": [[r["image_id"], r["cosine"], r["inliers"]] for r in d.get("ranked", [])],
        "strict": d.get("strict", []), "loose": d.get("loose", []), "passcode_read": d.get("passcode_read", [None, False]),
        "name_lines": d.get("name_lines", []), "measures": d.get("measures", {}),
        "edition_read": d.get("edition_read"), "clear": d.get("clear", [False, False]),
        "flip": d.get("flip"), "flip_gap": d.get("flip_gap"), "method": d.get("method"), "engine": d.get("engine"),
        "match_ms": d.get("match_ms"), "read_ms": d.get("read_ms"),
        "reading": d.get("reading"), "foil_full": (d.get("foil") or {}).get("full", 0.0),
    }


def load_run(path: Path) -> list[dict]:
    out = []
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass                     # a line cut off by a stop: that photo is simply done again
    return out


def run_synth(pipe, conn, folder: Path, out_path: Path, limit=None, minutes=18.0, max_gb=6.0, label=""):
    """Scan the photos of a synthetic set one by one, adding each result to out_path at once.
    Returns (photos done in total, photos in the set, why it stopped or None)."""
    truth = json.loads((folder / "truth.json").read_text(encoding="utf-8"))["photos"]
    if limit:
        truth = truth[:limit]
    done = {r["photo"] for r in load_run(out_path)}
    started, stopped = time.time(), None
    with open(out_path, "ab") as fh:
        for n, t in enumerate(truth):
            if t["photo"] in done:
                continue
            if time.time() - started > minutes * 60:
                stopped = f"time limit of {minutes:g} minutes"
                break
            if memory_gb() > max_gb:
                stopped = f"memory over {max_gb:g} GB"
                break
            image = intake.read_file(folder / t["photo"])
            t0 = time.perf_counter()
            res = pipe.scan(image, conn, debug=True)
            ms = (time.perf_counter() - t0) * 1000
            rec = {"photo": t["photo"], "situation": t["situation"], "ms": round(ms, 1), "n_truth": len(t["cards"]),
                   "n_found": len(res["cards"]), "find_ms": res.get("debug", {}).get("find_ms"),
                   "embed_ms": res.get("debug", {}).get("embed_ms"), "cards": []}
            used = set()
            for tc in t["cards"]:
                best_i, best_v = None, 0.0
                for i, c in enumerate(res["cards"]):
                    v = iou(tc["corners"], c["corners"])
                    if i not in used and v > best_v:
                        best_i, best_v = i, v
                hit = best_i is not None and best_v >= FOUND_IOU
                if hit:
                    used.add(best_i)
                rec["cards"].append({"truth": {k: v for k, v in tc.items() if k not in ("name", "corners")},
                                     "iou": round(best_v, 3), "out": _slim(res["cards"][best_i]) if hit else None})
            rec["extra"] = max(0, len(res["cards"]) - len(used))
            fh.write((json.dumps(rec, separators=(",", ":")) + "\n").encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
            done.add(t["photo"])
            del image, res, rec
            if len(done) % 10 == 0:
                gc.collect()
                print(f"  {label} {len(done)}/{len(truth)} photos, {ms / 1000:.1f} s last, {memory_gb():.1f} GB, "
                      f"{(time.time() - started) / 60:.1f} min", flush=True)
    return len(done), len(truth), stopped


def replay(out: dict, ref) -> dict:
    """The same card decided again from what was saved (picture scores, read strings), with the thresholds
    and rules as they are in the code now."""
    ranked = [{"image_id": i, "cosine": c, "inliers": n, "score": verify.combined(c, n)} for i, c, n in out["ranked"]]
    ranked.sort(key=lambda r: (-r["score"], -r["cosine"]))
    cands = pipeline_mod.candidates_from(ranked, ref)
    probs = quality.problems(out["measures"]) if out.get("measures") else out.get("problems", [])
    answer, edition, _chosen, _known, _era = pipeline_mod.conclude(
        cands, out["strict"], out["loose"], out["passcode_read"], out["name_lines"], out["edition_read"],
        out["clear"][0], out["clear"][1], ref, probs, reading=out.get("reading"), foil=out.get("foil_full") or 0.0)
    new = dict(out)
    new.update(candidates=[[c["card_id"], c["score"], c.get("source")] for c in answer["candidates"]],
               top_image=answer["candidates"][0]["image_id"] if answer["candidates"] else None,
               set_code=answer["set_code"], passcode=answer["passcode"], edition=edition,
               printing_ids=answer["printing_ids"][:6], n_printings=len(answer["printing_ids"]),
               best={k: answer["best"][k] for k in ("card_id", "printing_id", "confident")}, why=answer["best"]["why"],
               problems=probs, recheck_cards=[c["card_id"] for c in cands])
    return new


def score_card(truth: dict, out, ref) -> dict:
    """One truth card against the scanner's entry for it (None when the card was not found)."""
    row = {k: False for k in COUNTS}
    row["found"] = out is not None
    codes = ref.codes_of(truth["card_id"])            # newest set first, as the app lists them
    row["multi_code"] = len(codes) > 1
    if out is None:
        row["edition_unknown"] = True
        return row
    cid = truth["card_id"]
    e, r, f = out["embed_cards"], out["recheck_cards"], [c[0] for c in out["candidates"]]
    row.update(embed1=e[:1] == [cid], embed5=cid in e[:5], re1=r[:1] == [cid], re5=cid in r[:5],
               fin1=f[:1] == [cid], fin5=cid in f[:5])
    text = out["set_code"]["text"]
    best = out["best"]
    row["code_read"] = truth["set_code"] in out["raws"]
    row["code_ok"] = text == truth["set_code"]
    row["code_wrong"] = text is not None and text != truth["set_code"]
    row["code_blank"] = text is None
    row["named"] = best["card_id"] is not None
    row["named_wrong"] = best["card_id"] is not None and best["card_id"] != cid
    row["confident"] = bool(best["confident"])
    row["printing_ok"] = best["card_id"] == cid and row["code_ok"]
    row["wrong_confident"] = row["confident"] and not row["printing_ok"]
    row["wrong_card_confident"] = row["confident"] and best["card_id"] != cid
    ed = out["edition"]["value"]
    row["edition_" + ("unknown" if ed is None else "right" if ed == truth["edition"] else "wrong")] = True
    row["edition_wrong_confident"] = bool(out["edition"]["confident"]) and ed is not None and ed != truth["edition"]
    # the picture alone: its best card, and that card's newest printing (what the app lists first)
    if row["multi_code"]:
        pic_right = r[:1] == [cid] and codes[:1] == [truth["set_code"]]
        row["pic_printing_wrong"] = not pic_right
        row["code_fixed"] = (not pic_right) and row["printing_ok"]
        row["pic_printing_right_code_broke"] = pic_right and row["code_wrong"]
    if truth.get("image_id") is not None:              # which artwork (matters for alternate artworks)
        top_image = out.get("top_image", out["ranked"][0][0] if out["ranked"] else None)
        row["art_known"] = True
        row["art_ok"] = f[:1] == [cid] and top_image == truth["image_id"]
    row["tip_any"] = bool(out["problems"])
    row["problems"] = out["problems"]
    return row


def rows_of(records, ref, again=False):
    """Flat scored rows of a run. again=True decides every card anew with today's thresholds."""
    rows = []
    for rec in records:
        per = rec["ms"] / max(1, rec["n_truth"])
        for i, c in enumerate(rec["cards"]):
            out = c["out"]
            if out is not None and again:
                out = replay(out, ref)
            row = score_card(c["truth"], out, ref)
            row.update(situation=rec["situation"], ms=per, extra=rec.get("extra", 0) if i == 0 else 0,
                       tags=list(c["truth"].get("tags", [])))
            if out is not None:
                row["match_ms"], row["read_ms"] = out.get("match_ms"), out.get("read_ms")
                row["top_score"] = out["candidates"][0][1] if out["candidates"] else None
            if rec["n_truth"] == 1:
                row["find_ms"], row["embed_ms"] = rec.get("find_ms"), rec.get("embed_ms")
            rows.append(row)
    return rows


def _med(values, q=50):
    values = [v for v in values if v is not None]
    return round(float(np.percentile(values, q)), 0) if values else None


def summarise(rows):
    """Counts per situation, per tag and overall."""
    groups = defaultdict(list)
    for r in rows:
        groups[r["situation"]].append(r)
        groups["ALL"].append(r)
        if r["situation"] in SINGLE:
            groups["ONE CARD PER PHOTO"].append(r)
        for tag in r.get("tags", []):
            groups["tag:" + tag].append(r)
    out = {}
    for name, g in groups.items():
        s = {"cards": len(g), "extra_found": sum(r["extra"] for r in g),
             "ms_median": _med([r["ms"] for r in g]), "ms_p90": _med([r["ms"] for r in g], 90),
             "find_ms": _med([r.get("find_ms") for r in g]), "embed_ms": _med([r.get("embed_ms") for r in g]),
             "match_ms": _med([r.get("match_ms") for r in g]), "read_ms": _med([r.get("read_ms") for r in g])}
        for k in COUNTS:
            s[k] = sum(1 for r in g if r[k])
        tips = defaultdict(int)
        for r in g:
            for p in r.get("problems", []):
                tips[p] += 1
        s["tips"] = dict(tips)
        out[name] = s
    return out


def _order(summary):
    names = [k for k in SITUATION_WORDS if k in summary]
    names += sorted(k for k in summary if k not in SITUATION_WORDS and not k.startswith("tag:") and k not in ("ALL", "ONE CARD PER PHOTO"))
    names += [k for k in ("ONE CARD PER PHOTO", "ALL") if k in summary]
    return names


def tables(summary, title="") -> str:
    """The numbers of one run as markdown tables (no card names)."""
    def label(k):
        return SITUATION_WORDS.get(k, k[4:] if k.startswith("tag:") else k.lower().capitalize() if k.isupper() else k)

    L = []
    if title:
        L += [f"### {title}", ""]
    order = _order(summary)
    tags = sorted(k for k in summary if k.startswith("tag:"))
    L += ["Card found and card named (cards, then percent of the cards in that row):", "",
          "| Situation | Cards | Found | Top-1 picture alone | Top-5 picture alone | Top-1 after re-check | Top-5 after re-check | Top-1 after reading | Top-5 after reading |",
          "|---|---|---|---|---|---|---|---|---|"]
    for k in order + tags:
        s = summary[k]
        n = s["cards"]
        L.append(f"| {label(k)} | {n} | " + " | ".join(pct(s[x], n) for x in ("found", "embed1", "embed5", "re1", "re5", "fin1", "fin5")) + " |")
    L += ["", f"Outlines reported that were not a card: {summary['ALL']['extra_found']}.", "",
          "Set code and how sure the scanner said it was:", "",
          "| Situation | Cards | Set code read exactly | Set code right after correction | Set code wrong | Set code left blank | Card + set code right | Marked confident | Confident but wrong | of those: wrong card | Card named, wrong (confident or not) |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in order + tags:
        s = summary[k]
        n = s["cards"]
        L.append(f"| {label(k)} | {n} | " + " | ".join(pct(s[x], n) for x in (
            "code_read", "code_ok", "code_wrong", "code_blank", "printing_ok", "confident", "wrong_confident",
            "wrong_card_confident", "named_wrong")) + " |")
    L += ["", "Edition:", "", "| Situation | Cards | Right | Wrong | Left unknown | Wrong and marked sure |", "|---|---|---|---|---|---|"]
    for k in order + tags:
        s = summary[k]
        n = s["cards"]
        L.append(f"| {label(k)} | {n} | " + " | ".join(pct(s[x], n) for x in (
            "edition_right", "edition_wrong", "edition_unknown", "edition_wrong_confident")) + " |")
    a = summary["ALL"]
    if a["multi_code"]:
        m = a["multi_code"]
        L += ["", f"Cards printed in more than one set: {m}. The picture alone (best picture match, newest printing first) "
                  f"would have named the wrong printing for {pct(a['pic_printing_wrong'], m)} of them; reading the set code "
                  f"put {pct(a['code_fixed'], a['pic_printing_wrong'])} of those right. The picture alone was right and a "
                  f"misread code spoiled it: {a['pic_printing_right_code_broke']}."]
    if a["art_known"]:
        L += ["", "Right artwork shown first (the card and which of its artworks): " + "; ".join(
            f"{label(k)} {pct(summary[k]['art_ok'], summary[k]['art_known'])}" for k in ["ALL"] + [t for t in tags if "artwork" in t]) + "."]
    L += ["", "Seconds per card (whole scan; one-card photos also show the steps):", "",
          "| Situation | Median | 9 of 10 under | Find | Picture match | Re-check | Reading |", "|---|---|---|---|---|---|---|"]

    def sec(v):
        return "" if v is None else f"{v / 1000:.2f}"
    for k in order:
        s = summary[k]
        L.append(f"| {label(k)} | {sec(s['ms_median'])} | {sec(s['ms_p90'])} | {sec(s['find_ms'])} | {sec(s['embed_ms'])} | {sec(s['match_ms'])} | {sec(s['read_ms'])} |")
    L += ["", "Retake tips that fired (cards):", "", "| Situation | Cards | Any tip | Which |", "|---|---|---|---|"]
    for k in order:
        s = summary[k]
        L.append(f"| {label(k)} | {s['cards']} | {s['tip_any']} | " + ", ".join(f"{n} {c}" for n, c in sorted(s["tips"].items())) + " |")
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------------------------------- Whatnot captures

def run_whatnot(pipe, conn, folder: Path, save=None):
    """Real camera captures of the owner's Whatnot scanner. Read only. Only some carry a card name."""
    out = {"captures": 0, "frames_found": 0, "frames": 0, "debug_found": 0, "debug_frames": 0,
           "named_captures": 0, "named_cards": 0, "named_not_in_index": 0,
           "crops": 0, "crop_embed1": 0, "crop_embed5": 0, "crop_re1": 0, "crop_re5": 0, "crop_fin1": 0, "crop_fin5": 0,
           "crop_named": 0, "crop_named_wrong": 0, "crop_confident": 0, "crop_wrong_confident": 0,
           "full": 0, "full_found": 0, "full_embed1": 0, "full_embed5": 0, "full_re1": 0, "full_re5": 0,
           "full_fin1": 0, "full_fin5": 0, "full_code_read": 0, "full_named": 0, "full_named_wrong": 0,
           "full_confident": 0, "full_wrong_confident": 0, "crop_ms": [], "full_ms": [],
           "crop_right_scores": [], "crop_wrong_scores": []}
    names = {r["name"].lower(): r["card_id"] for r in conn.execute("SELECT card_id, name FROM cards")}
    indexed = set(int(i) for i in pipe.index.ids)
    arts = defaultdict(set)
    for r in conn.execute("SELECT card_id, image_id FROM artworks"):
        arts[r["card_id"]].add(r["image_id"])
    seen_names = set()
    for meta_path in sorted((folder / "training").glob("*/*/meta.json")):
        out["captures"] += 1
        cap = meta_path.parent
        full = cap / "full.jpg"
        frame = embed.read_image(full) if full.exists() else None
        if frame is not None:
            out["frames"] += 1
            out["frames_found"] += 1 if detect.find_cards(frame) else 0
        try:
            name = json.loads(meta_path.read_text(encoding="utf-8")).get("card")
        except ValueError:
            name = None
        if not name:
            continue
        out["named_captures"] += 1
        seen_names.add(name.lower())
        cid = names.get(name.lower())
        if cid is None or not (arts.get(cid, set()) & indexed):
            out["named_not_in_index"] += 1
            continue
        for crop_path in sorted(cap.glob("[0-9][0-9].jpg")):
            crop = embed.read_image(crop_path)
            if crop is None:
                continue
            t0 = time.perf_counter()
            res = pipe.scan(crop, conn, debug=True, whole_image_is_card=True)
            out["crop_ms"].append((time.perf_counter() - t0) * 1000)
            card = res["cards"][0]
            d = card["debug"]
            fin = [c["card_id"] for c in card["candidates"]]
            best = card["best"]
            out["crops"] += 1
            out["crop_embed1"] += d["embed_cards"][:1] == [cid]
            out["crop_embed5"] += cid in d["embed_cards"][:5]
            out["crop_re1"] += d["recheck_cards"][:1] == [cid]
            out["crop_re5"] += cid in d["recheck_cards"][:5]
            out["crop_fin1"] += fin[:1] == [cid]
            out["crop_fin5"] += cid in fin[:5]
            out["crop_named"] += best["card_id"] is not None
            out["crop_named_wrong"] += best["card_id"] is not None and best["card_id"] != cid
            out["crop_confident"] += bool(best["confident"])
            out["crop_wrong_confident"] += bool(best["confident"]) and best["card_id"] != cid
            # picture scores [cosine, fitting points] of the right card and of the best other card (numbers only)
            mine = [r for r in d["ranked"] if r["image_id"] in arts[cid]]
            other = [r for r in d["ranked"] if r["image_id"] not in arts[cid]]
            if mine:
                out["crop_right_scores"].append([mine[0]["cosine"], mine[0]["inliers"]])
            if other:
                out["crop_wrong_scores"].append([other[0]["cosine"], other[0]["inliers"]])
        if frame is not None:
            t0 = time.perf_counter()
            res = pipe.scan(frame, conn, debug=True)
            out["full_ms"].append((time.perf_counter() - t0) * 1000)
            out["full"] += 1
            if res["cards"]:
                out["full_found"] += 1
                card = max(res["cards"], key=lambda c: c["debug"]["width_px"])
                d = card["debug"]
                fin = [c["card_id"] for c in card["candidates"]]
                best = card["best"]
                out["full_embed1"] += d["embed_cards"][:1] == [cid]
                out["full_embed5"] += cid in d["embed_cards"][:5]
                out["full_re1"] += d["recheck_cards"][:1] == [cid]
                out["full_re5"] += cid in d["recheck_cards"][:5]
                out["full_fin1"] += fin[:1] == [cid]
                out["full_fin5"] += cid in fin[:5]
                out["full_code_read"] += card["set_code"]["text"] is not None and best["card_id"] == cid
                out["full_named"] += best["card_id"] is not None
                out["full_named_wrong"] += best["card_id"] is not None and best["card_id"] != cid
                out["full_confident"] += bool(best["confident"])
                out["full_wrong_confident"] += bool(best["confident"]) and best["card_id"] != cid
        del frame
        if save:
            save(dict(out, partial=True, crop_ms=None, full_ms=None))
        print(f"  whatnot: named capture {out['named_captures']} done, {out['crops']} crops, {memory_gb():.1f} GB", flush=True)
    out["named_cards"] = len(seen_names)
    for jpg in sorted((folder / "debug").glob("*.jpg")):
        frame = embed.read_image(jpg)
        if frame is None:
            continue
        out["debug_frames"] += 1
        out["debug_found"] += 1 if detect.find_cards(frame) else 0
    for key in ("crop_ms", "full_ms"):
        ms = out.pop(key)
        out[key + "_median"] = round(float(np.median(ms)), 0) if ms else None
    return {k: (int(v) if isinstance(v, (bool, np.integer)) else v) for k, v in out.items()}


def whatnot_lines(w) -> list[str]:
    return [
        f"- Captures: {w['captures']}; with a card name: {w['named_captures']} ({w['named_cards']} different cards); "
        f"{w['named_not_in_index']} of those could not be scored (card not in the index).",
        f"- An outline was found in {pct(w['frames_found'], w['frames'])} of the capture frames and in "
        f"{pct(w['debug_found'], w['debug_frames'])} of the frames that scanner had saved as failures. No corner "
        "positions are stored with them, so this counts 'an outline was found', not 'the outline is right'.",
        f"- Straightened crops of the named captures: {w['crops']}. Card top-1 / top-5: picture alone "
        f"{pct(w['crop_embed1'], w['crops'])} / {pct(w['crop_embed5'], w['crops'])}; after re-check "
        f"{pct(w['crop_re1'], w['crops'])} / {pct(w['crop_re5'], w['crops'])}; after reading "
        f"{pct(w['crop_fin1'], w['crops'])} / {pct(w['crop_fin5'], w['crops'])}. A card was named for "
        f"{pct(w['crop_named'], w['crops'])}, a wrong one for {pct(w['crop_named_wrong'], w['crops'])}; marked confident "
        f"{pct(w['crop_confident'], w['crops'])}, confident and wrong {pct(w['crop_wrong_confident'], w['crops'])}.",
        f"- Whole frames of the named captures: {w['full']}; card found {pct(w['full_found'], w['full'])}; top-1 / top-5 "
        f"picture alone {pct(w['full_embed1'], w['full'])} / {pct(w['full_embed5'], w['full'])}; after re-check "
        f"{pct(w['full_re1'], w['full'])} / {pct(w['full_re5'], w['full'])}; after reading "
        f"{pct(w['full_fin1'], w['full'])} / {pct(w['full_fin5'], w['full'])}; a card named {pct(w['full_named'], w['full'])}, "
        f"a wrong one {pct(w['full_named_wrong'], w['full'])}; marked confident {pct(w['full_confident'], w['full'])}, "
        f"confident and wrong {pct(w['full_wrong_confident'], w['full'])}.",
        "- Set code, edition and rarity cannot be scored on these: nobody has labelled them.",
    ]


# ---------------------------------------------------------------------------------------- the owner's photos

def collection_truth(conn, target: Path) -> int:
    """Write a truth CSV from the owner's own confirmed scans: every card in the collection that still has the
    photo it was scanned from, with the printing the owner confirmed. Read only; returns the number of rows."""
    rows = conn.execute(
        "SELECT i.photo AS photo, p.set_code AS set_code, p.rarity AS rarity, i.edition AS edition"
        " FROM items i JOIN printings p ON p.printing_id = i.printing_id"
        " JOIN scans s ON s.photo = i.photo AND s.status = 'confirmed'"
        " WHERE i.photo IS NOT NULL AND i.photo != '' GROUP BY i.item_id ORDER BY i.photo").fetchall()
    with open(target, "w", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        out.writerow(["photo", "set_code", "rarity", "edition"])
        for r in rows:
            out.writerow([r["photo"], r["set_code"], r["rarity"] or "", r["edition"] or ""])
    return len(rows)


def run_owner(pipe, conn, folder: Path, truth_csv: Path):
    by_photo = defaultdict(list)
    with open(truth_csv, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            photo = (row.get("photo") or "").strip()
            if photo:
                by_photo[photo].append({"set_code": (row.get("set_code") or "").strip().upper(),
                                        "rarity": (row.get("rarity") or "").strip(),
                                        "edition": (row.get("edition") or "").strip()})
    s = defaultdict(int)
    times = []
    rows = []                                            # one line per card of the list, for the table
    code_card = {}
    for r in conn.execute("SELECT set_code, card_id FROM printings"):
        code_card.setdefault(r["set_code"].upper(), r["card_id"])
    for n, (photo, want) in enumerate(sorted(by_photo.items())):
        path = folder / photo
        s["photos"] += 1
        s["cards"] += len(want)
        if not path.exists():
            s["photo_missing"] += 1
            continue
        try:
            image = intake.read_file(path)
        except intake.IntakeError:
            s["photo_unreadable"] += 1
            continue
        t0 = time.perf_counter()
        res = pipe.scan(image, conn, debug=True)
        took = time.perf_counter() - t0
        times.append(took * 1000 / max(1, len(want)))
        s["tips"] += bool(res["quality"].get("tips"))
        s["over_3s"] += took / max(1, len(want)) > 3.0
        del image
        got = list(res["cards"])
        s["found"] += min(len(got), len(want))
        s["extra_found"] += max(0, len(got) - len(want))
        pairs = []
        for w in want:                                   # pair by set code first, the rest in order
            hit = next((c for c in got if (c["set_code"]["text"] or "").upper() == w["set_code"]), None)
            if hit is not None:
                got.remove(hit)
            pairs.append([w, hit])
        for pair in pairs:
            if pair[1] is None and got:
                pair[1] = got.pop(0)
        for w, c in pairs:
            line = {"photo": photo[:8], "set_code": w["set_code"], "found": c is not None, "card": None, "code": None,
                    "edition": None, "confident": False, "seconds": round(took, 2),
                    "route": res.get("debug", {}).get("route"), "why": "", "picture": None}
            rows.append(line)
            if c is None:
                continue
            cid = code_card.get(w["set_code"])
            line.update(card=None if cid is None else c["best"]["card_id"] == cid,
                        code=(c["set_code"]["text"] or "").upper() == w["set_code"] if c["set_code"]["text"] else None,
                        edition=None if (not w["edition"] or c["edition"]["value"] is None) else c["edition"]["value"] == w["edition"],
                        confident=bool(c["best"]["confident"]), why=c["best"]["why"])
            cands = [x["card_id"] for x in c["candidates"]]
            best = c["best"]
            if cid is None:
                s["card_not_in_data"] += 1
            else:
                s["card_top1"] += cands[:1] == [cid]
                dbg = c.get("debug", {})
                s["picture_top1"] += dbg.get("embed_cards", [])[:1] == [cid]       # the picture alone
                s["recheck_top1"] += dbg.get("recheck_cards", [])[:1] == [cid]     # ... after its re-check
                line["picture"] = dbg.get("recheck_cards", [])[:1] == [cid]
                s["card_top5"] += cid in cands[:5]
                s["card_named_wrong"] += best["card_id"] is not None and best["card_id"] != cid
                s["wrong_card_confident"] += bool(best["confident"]) and best["card_id"] != cid
            text = (c["set_code"]["text"] or "").upper()
            s["code_right"] += text == w["set_code"]
            s["code_wrong"] += bool(text) and text != w["set_code"]
            s["code_blank"] += not text
            s["confident"] += bool(best["confident"])
            s["wrong_confident"] += bool(best["confident"]) and text != w["set_code"]
            ed = c["edition"]["value"]
            if w["edition"]:
                s["edition_right" if ed == w["edition"] else "edition_unknown" if ed is None else "edition_wrong"] += 1
            if w["rarity"]:
                hints = [h["rarity"] for h in c["rarity_hints"]]
                s["rarity_rows"] += 1
                s["rarity_first"] += hints[:1] == [w["rarity"]]
                s["rarity_listed"] += w["rarity"] in hints
        if (n + 1) % 10 == 0:
            print(f"  {n + 1}/{len(by_photo)} photos", flush=True)
    out = {k: int(v) for k, v in s.items()}
    out["ms_median"] = round(float(np.median(times)), 0) if times else None
    out["ms_worst"] = round(float(max(times)), 0) if times else None
    out["rows"] = rows
    return out


def owner_table(rows) -> list[str]:
    """One line per card of the truth list. Blank set code or edition = the scanner left it open."""
    def word(v):
        return "not found" if v is None else "right" if v else "WRONG"

    def cell(v):
        return "left open" if v is None else "right" if v else "WRONG"
    lines = ["| photo | set code in the list | card | picture alone | set code | edition | confident | seconds | found by |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if not r["found"]:
            lines.append(f"| {r['photo']} | {r['set_code']} | not found | | | | | {r['seconds']} | |")
            continue
        lines.append(f"| {r['photo']} | {r['set_code']} | {word(r['card'])} | {'right' if r['picture'] else 'not right'} | {cell(r['code'])} | {cell(r['edition'])} | "
                     f"{'yes' if r['confident'] else 'no'} | {r['seconds']} | "
                     f"{'the outline' if r['route'] == 'outline' else 'the printed text'} |")
    return lines


OWNER_WORDS = [
    ("photos", "photos in the truth list"), ("photo_missing", "photos named in the list but not in the folder"),
    ("photo_unreadable", "photos that could not be opened"), ("cards", "cards in the truth list"),
    ("found", "cards found"), ("extra_found", "outlines that were not a card"),
    ("card_not_in_data", "set codes of the list the app does not know"),
    ("picture_top1", "right card first by the picture alone"), ("recheck_top1", "... after the picture re-check"),
    ("card_top1", "right card first after reading"), ("card_top5", "right card in the first five"),
    ("card_named_wrong", "a wrong card named"), ("wrong_card_confident", "a wrong card marked confident"),
    ("code_right", "set code right"), ("code_wrong", "set code wrong"), ("code_blank", "set code left blank"),
    ("confident", "marked confident"), ("wrong_confident", "marked confident with a wrong set code"),
    ("edition_right", "edition right"), ("edition_wrong", "edition wrong"), ("edition_unknown", "edition left unknown"),
    ("rarity_rows", "cards with a rarity in the list"), ("rarity_first", "that rarity suggested first"),
    ("rarity_listed", "that rarity among the suggestions"), ("tips", "photos that got a retake tip"),
    ("ms_median", "milliseconds per card (median)"), ("ms_worst", "milliseconds per card (slowest photo)"),
    ("over_3s", "photos over 3 seconds per card"),
]


# ---------------------------------------------------------------------------------------- model comparison

def run_bakeoff(conn, folder: Path, models, budget_s: float, store: Path):
    """Embedding alone, on cards straightened with the TRUE corners (so only the model differs)."""
    truth = json.loads((folder / "truth.json").read_text(encoding="utf-8"))["photos"]
    art_card = {r["image_id"]: r["card_id"] for r in conn.execute("SELECT image_id, card_id FROM artworks")}
    smalls, wanted = [], []
    for t in truth:
        image = intake.read_file(folder / t["photo"])
        for tc in t["cards"]:
            q = np.asarray(tc["corners"], np.float32)
            dst = np.array([[0, 0], [detect.SMALL_W - 1, 0], [detect.SMALL_W - 1, detect.SMALL_H - 1], [0, detect.SMALL_H - 1]], np.float32)
            smalls.append(cv2.warpPerspective(image, cv2.getPerspectiveTransform(q, dst), (detect.SMALL_W, detect.SMALL_H)))
            wanted.append(tc["card_id"])
        del image
    out, started = {}, time.time()
    for model in models:
        if time.time() - started > budget_s:
            out[model] = {"skipped": "time budget used up"}
            continue
        t0 = time.time()
        try:
            emb = embed.Embedder(model)
        except Exception as exc:
            out[model] = {"skipped": f"could not load: {exc.__class__.__name__}"}
            continue
        load_s = time.time() - t0
        index = embed.Index(store / "bakeoff_index", model)
        embed.build(emb, paths.img_dir("cropped"), index)
        t1 = time.time()
        vecs = emb.embed([w for s in smalls for w in embed.query_windows(s)])
        per_ms = (time.time() - t1) * 1000 / max(1, len(smalls))
        top1 = top5 = 0
        for i, cid in enumerate(wanted):
            cards = []
            for image_id, _ in index.search(vecs[4 * i:4 * i + 4])["top"]:
                c = art_card.get(image_id)
                if c is not None and c not in cards:
                    cards.append(c)
            top1 += cards[:1] == [cid]
            top5 += cid in cards[:5]
        out[model] = {"cards": len(wanted), "top1": top1, "top5": top5, "dim": emb.dim, "references": len(index),
                      "load_s": round(load_s, 1), "embed_ms_per_card": round(per_ms, 1), "device": emb.device}
        print(f"  {model}: top-1 {pct(top1, len(wanted))}, top-5 {pct(top5, len(wanted))}", flush=True)
        del emb
    return out


# ---------------------------------------------------------------------------------------- main

def _save(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(json.dumps(obj, indent=1).encode("utf-8"))
    os.replace(tmp, path)


def thresholds_now() -> dict:
    return {"quality": dict(quality.THRESHOLDS), "STRONG_PICTURE": decide.STRONG_PICTURE,
            "WEAK_PICTURE": decide.WEAK_PICTURE, "NAME_MATCH": decide.NAME_MATCH,
            "recheck": {k: getattr(verify, k) for k in ("MIN_INLIERS", "FULL_INLIERS", "COSINE_SHARE") if hasattr(verify, k)}}


def main() -> int:
    ap = argparse.ArgumentParser(description="Measure the scanner.")
    ap.add_argument("--data", help="data folder with the card data and the picture index (default: the app's own); read only")
    ap.add_argument("--store", help="where results are written (default: a scan_eval folder beside the data folder)")
    ap.add_argument("--synth", help="folder of synthetic photos + truth.json")
    ap.add_argument("--run", help="name of this run (default: the photo folder's name + the device)")
    ap.add_argument("--replay", metavar="RUN", help="score a finished run again with today's thresholds (no photos opened)")
    ap.add_argument("--as-saved", action="store_true", help="with --replay: score the answers as they were saved")
    ap.add_argument("--whatnot", help="the Whatnot project's data folder (read only)")
    ap.add_argument("--photos", help="folder of the owner's photos")
    ap.add_argument("--truth", help="truth CSV for --photos: photo,set_code,rarity,edition")
    ap.add_argument("--from-collection", action="store_true",
                    help="use the cards you scanned and confirmed in the app as the truth list "
                         "(their photos in the data folder; nothing is written there)")
    ap.add_argument("--device", default="auto", choices=("auto", "cpu", "cuda"),
                    help="auto = the graphics card only when it has 1.5 GB free")
    ap.add_argument("--limit", type=int, default=0, help="only the first N synthetic photos")
    ap.add_argument("--minutes", type=float, default=18.0, help="stop a synthetic run after this long (run again to go on)")
    ap.add_argument("--max-gb", type=float, default=6.0, help="stop a synthetic run above this much memory")
    ap.add_argument("--fresh", action="store_true", help="forget what this run already did")
    ap.add_argument("--bakeoff", action="store_true", help="compare embedding models on the synthetic photos")
    ap.add_argument("--bakeoff-models", default="facebook/dinov2-small|openai/clip-vit-base-patch32|google/siglip2-base-patch16-224")
    ap.add_argument("--bakeoff-minutes", type=float, default=20.0)
    args = ap.parse_args()
    if args.data:
        paths.set_data_dir(args.data)
    data = paths.data_dir()
    if args.store:
        store = Path(args.store)
    elif args.photos and not args.from_collection and data.resolve() not in Path(args.photos).resolve().parents:
        store = Path(args.photos)
    else:                                  # also for photos kept inside the data folder: nothing is written there
        store = data.parent / "scan_eval" / data.name
    store.mkdir(parents=True, exist_ok=True)
    conn = open_ro()
    today = db.today()
    pipe = None

    def pipeline():
        nonlocal pipe
        if pipe is None:
            device = pick_device(args.device)
            print(f"loading the scanner on: {device}", flush=True)
            pipe = Pipeline(device=device)
            pipe.load()
        return pipe

    def report(name, records, again, extra):
        ref = lookup.Ref(conn)
        summary = summarise(rows_of(records, ref, again=again))
        result = dict(extra, run=name, date=today, photos=len(records), summary=summary, thresholds=thresholds_now(),
                      decided="again with the thresholds above" if again else "as saved by the run")
        suffix = "" if not again else "-replayed"
        _save(store / f"results-{name}{suffix}.json", result)
        (store / f"tables-{name}{suffix}.md").write_bytes(tables(summary, f"{name} ({result['decided']})").encode("utf-8"))
        a = summary["ALL"]
        print(f"{name}: {a['cards']} cards; found {pct(a['found'], a['cards'])}; top-1 picture {pct(a['embed1'], a['cards'])}, "
              f"re-check {pct(a['re1'], a['cards'])}, after reading {pct(a['fin1'], a['cards'])}; code right "
              f"{pct(a['code_ok'], a['cards'])}; confident {pct(a['confident'], a['cards'])}; confident but wrong "
              f"{pct(a['wrong_confident'], a['cards'])} (wrong card {a['wrong_card_confident']}); wrong card named "
              f"{pct(a['named_wrong'], a['cards'])}; {a['ms_median']} ms per card")
        print(f"tables: {store / f'tables-{name}{suffix}.md'}")

    if args.replay:
        records = load_run(store / f"run-{args.replay}.jsonl")
        if not records:
            print(f"No saved run called {args.replay} in {store}")
            return 2
        report(args.replay, records, not args.as_saved, {})
        return 0

    if args.synth and not args.bakeoff:
        folder = Path(args.synth)
        p = pipeline()
        name = args.run or f"{folder.name}-{p.embedder.device}"
        out_path = store / f"run-{name}.jsonl"
        if args.fresh and out_path.exists():
            out_path.unlink()
        done, total, stopped = run_synth(p, conn, folder, out_path, args.limit or None, args.minutes, args.max_gb, name)
        report(name, load_run(out_path), False,
               {"references": len(p.index), "model": p.model_name, "device": p.embedder.device, "photos_in_set": total})
        if stopped:
            print(f"STOPPED EARLY ({stopped}) at {done} of {total} photos. Run the same command again to go on.")
            return 3
    if args.bakeoff and args.synth:
        _save(store / "results-bakeoff.json", {"date": today, "models": run_bakeoff(
            conn, Path(args.synth), args.bakeoff_models.split("|"), args.bakeoff_minutes * 60, store)})
    if args.whatnot:
        p = pipeline()
        target = store / f"results-whatnot-{p.embedder.device}.json"
        w = dict(run_whatnot(p, conn, Path(args.whatnot), save=lambda o: _save(target, o)),
                 date=today, references=len(p.index), device=p.embedder.device)
        _save(target, w)
        print("\n".join(whatnot_lines(w)))
        print(f"crop: {w['crop_ms_median']} ms, whole frame: {w['full_ms_median']} ms (median)")
    if args.from_collection:
        args.photos = str(data / "photos")
        args.truth = str(store / "truth-from-collection.csv")
        count = collection_truth(conn, Path(args.truth))
        print(f"{count} confirmed scans in the collection still have their photo; truth list: {args.truth}")
        if not count:
            print("Nothing to test yet: scan cards in the app and confirm them first.")
            return 2
    if args.photos:
        if not args.truth:
            print("--photos needs --truth (a CSV: photo,set_code,rarity,edition)")
            return 2
        p = pipeline()
        numbers = run_owner(p, conn, Path(args.photos), Path(args.truth))
        _save(store / "scan-results.json", {"date": today, "device": p.embedder.device, "references": len(p.index),
                                            "numbers": numbers})
        lines = [f"# The owner's photos against a truth list ({today})", "",
                 f"REAL photos. Picture index: {len(p.index)} pictures. Ran on: {p.embedder.device}.", ""]
        lines += [f"- {words}: {numbers[k]}" for k, words in OWNER_WORDS if k in numbers]
        lines += ["", "Photo names are cut to their first 8 characters.", ""] + owner_table(numbers["rows"])
        (store / "scan-results.md").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        print("\n".join(lines))
        print(f"saved: {store / 'scan-results.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
