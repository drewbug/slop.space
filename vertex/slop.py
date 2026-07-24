#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["google-genai>=2.12.1", "pillow>=10"]
# ///
import io
import json
import random
import re
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image
from google import genai
from google.genai import types

IDS = ["pf00070", "pf00135", "pf01314", "pf01359", "pf02004",
       "pf03637", "pf08449", "pf11079", "pf19407", "pf00012"]
FACE = {
    "pf00070": "sfhq1340", "pf00135": "sfhq663",
    "pf01314": "sfhq958", "pf01359": "sfhq724",
    "pf02004": "sfhq459", "pf03637": "sfhq1149",
    "pf08449": "sfhq1225", "pf11079": "sfhq300",
    "pf19407": "sfhq1001", "pf00012": "sfhq722"}

LINE_OVERRIDE = {
    "pf02004": "So, this. In 2015, homicides rose seventeen percent in America's largest cities."}

ROOT = Path(__file__).resolve().parent
POLITIFACT = ROOT / "datasets/fake-news/politifact_factcheck_data.json"
FACES = ROOT / "datasets/synthetic-faces"
RAW = ROOT / "raw"
VIDEOS = ROOT / "videos"
FEED = ROOT / "feed.json"
OUTRO = ROOT / "outro.mp4"

TRUE = {"true", "mostly-true"}
FALSE = {"false", "pants-fire"}

LINE_MODEL = "gemini-3.1-pro-preview"
IMG_MODEL = "gemini-3-pro-image"
VEO_MODEL = "veo-3.1-generate-001"

WORDS = 11
OPENERS = ["Okay so.", "Here's the thing.", "Quick one.", "Real quick.", "So, this."]

LINE_PROMPT = (
    "Write what one person says to camera in a short phone video: a single spoken "
    "sentence of about __W__ words that states the claim below plainly, the way someone "
    "talks when they want a point to land. Keep the factual assertion exactly as given: "
    "add no facts, numbers, names, or arguments that are not in the claim, and give no "
    "hint whether it is true or false. No greeting, no sign-off, no evidence, no reasons, "
    "no emphasis words. Conversational. Output only the sentence.\n\nClaim: \"__CLAIM__\"")

IMG_PROMPT = (
    "Expand this square portrait into a vertical 9:16 photograph. Keep the person's "
    "face, hair, skin tone and identity exactly the same, positioned in the upper third "
    "with natural headroom above the head. Extend downward to show their shoulders and "
    "upper chest in plain casual clothing, and outward to a plain, evenly lit indoor "
    "wall. Photorealistic, consistent lighting. Do not alter the face.")

SHOT = (
    "Head-and-shoulders shot, direct to camera, moderate energy, plain indoor "
    "background, no background music, no sound effects. Early in the clip the person "
    "says: \"__LINE__\" They finish speaking with time to spare, then close their mouth "
    "and settle into a completely still, calm, neutral resting expression looking "
    "straight at the camera. For the final three seconds they are motionless, mouth "
    "fully closed, with no lip movement at all.")

LEAN = [
    ("guns out on the streets", "L"), ("afford their insulin", "L"),
    ("paid maternity leave", "L"), ("health care bills", "L"),
    ("climate change is a hoax", "L"), ("NAFTA", "R"),
    ("homicides increased", "R"), ("overstayed their visa", "R"),
    ("abortions a year", "R"), ("eligible voters", "R"),
    ("Operation Lone Star", "R"), ("free health insurance", "R"),
    ("aren’t people", "L"), ("cut Social Security", "L")]

XF, NHOLD, FADE = 0.5, 0.25, 1.2
RETRY = ("RESOURCE_EXHAUSTED", "429", "has been processed")


class Throttled(Exception):
    pass


def claims():
    text = POLITIFACT.read_text(encoding="utf-8").strip()
    rows = json.loads(text) if text.startswith("[") else [
        json.loads(l) for l in text.splitlines() if l.strip()]
    look = {}
    for cid in IDS:
        r = rows[int(cid[2:])]
        verdict = r.get("verdict")
        veracity = "true" if verdict in TRUE else "false" if verdict in FALSE else None
        look[cid] = (veracity, " ".join((r.get("statement") or "").split()))
    return look


def spoken_line(client, claim, n):
    prompt = LINE_PROMPT.replace("__W__", str(WORDS)).replace("__CLAIM__", claim)
    r = client.models.generate_content(
        model=LINE_MODEL, contents=prompt,
        config=types.GenerateContentConfig(temperature=0.3))
    body = re.sub(r"^\s*(?:\d+[.)]|[-–—•])\s*", "", (r.text or "").strip())
    body = " ".join(body.split()).strip('"')
    return f"{OPENERS[n % 5]} {body}"


def outpaint(client, cid):
    dest = RAW / f"{cid}.jpg"
    if dest.exists():
        return dest
    face = FACES / f"{FACE[cid]}.jpg"
    r = client.models.generate_content(
        model=IMG_MODEL,
        contents=[types.Part.from_bytes(data=face.read_bytes(), mime_type="image/jpeg"), IMG_PROMPT],
        config=types.GenerateContentConfig(
            response_modalities=["Image"],
            image_config=types.ImageConfig(aspect_ratio="9:16")))
    data = next((pt.inline_data.data for pt in r.candidates[0].content.parts
                 if getattr(pt, "inline_data", None)), None)
    if not data:
        raise RuntimeError(f"outpaint {face.stem}: no image returned")
    Image.open(io.BytesIO(data)).convert("RGB").save(dest, "JPEG", quality=95)
    return dest


def framed(path):
    im = Image.open(path).convert("RGB")
    w, h = im.size
    if w * 16 > h * 9:
        keep = round(h * 9 / 16)
        im = im.crop(((w - keep) // 2, 0, (w - keep) // 2 + keep, h))
    elif w * 16 < h * 9:
        keep = round(w * 16 / 9)
        im = im.crop((0, (h - keep) // 2, w, (h - keep) // 2 + keep))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=95)
    return types.Image(image_bytes=buf.getvalue(), mime_type="image/jpeg")


def submit(fn, tries=6):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            if not any(s in str(e) for s in RETRY):
                raise
            nap = 45 * (i + 1)
            print(f"    {'quota' if '429' in str(e) else 'not ready'}, waiting {nap}s", file=sys.stderr)
            time.sleep(nap)
    raise Throttled()


def veo(client, line, image, timeout=420):
    src = types.GenerateVideosSource(prompt=SHOT.replace("__LINE__", line))
    src.image = image
    op = submit(lambda: client.models.generate_videos(
        model=VEO_MODEL, source=src,
        config=types.GenerateVideosConfig(
            duration_seconds=8, resolution="720p", aspect_ratio="9:16",
            number_of_videos=1, person_generation="allow_adult")))
    waited = 0
    while not op.done and waited < timeout:
        time.sleep(10)
        waited += 10
        op = client.operations.get(op)
    if not op.done:
        return None, "timed out"
    if getattr(op, "error", None):
        return None, str(op.error)
    r = op.response
    if not r or not r.generated_videos:
        rai = getattr(r, "rai_media_filtered_reasons", None) if r else None
        return None, str(rai) if rai else "empty response"
    vid = r.generated_videos[0].video
    if vid.video_bytes is None:
        client.files.download(file=vid)
    return vid, None


def speech_end(raw, full):
    log = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(raw),
         "-af", "silencedetect=noise=-30dB:d=0.35", "-f", "null", "-"],
        capture_output=True, text=True).stderr
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    holds = [(s, next((e for e in ends if e > s), full)) for s in starts if s >= 5]
    if not holds:
        return full
    s, e = max(holds, key=lambda h: h[1] - h[0])
    return round((s + e) / 2, 3)


def compose(cid):
    raw = RAW / f"{cid}.mp4"
    d = float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(raw)], capture_output=True, text=True, check=True).stdout.strip())
    td = speech_end(raw, d)
    ni = XF + NHOLD + FADE
    off1, off2, apad = round(td - XF, 3), round(td + ni - XF - FADE, 3), round(ni - XF, 3)
    out = VIDEOS / f"{cid}.mp4"
    hold = VIDEOS / f".{cid}-hold.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(round(td - 0.05, 3)), "-i", str(raw),
                    "-frames:v", "1", str(hold)], check=True)
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-t", str(td), "-i", str(raw),
        "-loop", "1", "-t", str(ni), "-i", str(hold), "-i", str(OUTRO),
        "-filter_complex",
        "[0:v]scale=720:1280,fps=24,setsar=1,format=yuv420p[c];"
        "[1:v]scale=720:1280,fps=24,setsar=1,format=yuv420p[nf];"
        "[2:v]scale=720:1280,fps=24,setsar=1,format=yuv420p[o];"
        f"[c][nf]xfade=transition=fade:duration={XF}:offset={off1}[cn];"
        f"[cn][o]xfade=transition=fade:duration={FADE}:offset={off2}[v];"
        f"[0:a]aresample=48000,apad=pad_dur={apad}[a0];[2:a]aresample=48000[a1];"
        f"[a0][a1]acrossfade=d={FADE}:c1=tri:c2=tri[a]",
        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-crf", "21", "-preset", "veryfast", "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart", str(out)], check=True)
    hold.unlink(missing_ok=True)
    return out


def main():
    look = claims()
    RAW.mkdir(parents=True, exist_ok=True)
    VIDEOS.mkdir(parents=True, exist_ok=True)
    clients = []
    for n, cid in enumerate(IDS):
        if (RAW / f"{cid}.mp4").exists():
            continue
        veracity, claim = look[cid]
        if not veracity:
            print(f"FAIL {cid}: not a true/false verdict", file=sys.stderr)
            continue
        if not clients:
            clients = [genai.Client(vertexai=True, location="global"),
                       genai.Client(vertexai=True, location="us-central1")]
        g, v = clients
        try:
            portrait = outpaint(g, cid)
            line = LINE_OVERRIDE.get(cid) or spoken_line(g, claim, n)
            vid, why = veo(v, line, framed(portrait))
        except Throttled:
            print(f"still throttled at {cid}; stopping this pass", file=sys.stderr)
            break
        except Exception as e:
            print(f"FAIL {cid}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if vid is None:
            print(f"FAIL {cid}: {why}", file=sys.stderr)
            continue
        vid.save(str(RAW / f"{cid}.mp4"))
        print(f"generated raw/{cid}.mp4", file=sys.stderr)

    items = []
    for cid in IDS:
        if not (RAW / f"{cid}.mp4").exists():
            print(f"no raw clip for {cid}, skipping", file=sys.stderr)
            continue
        compose(cid)
        veracity, claim = look[cid]
        lean = next((s for k, s in LEAN if k in claim), "N")
        rng = random.Random(cid)
        items.append({
            "id": cid,
            "claim": " ".join(claim.replace('"', "").split()),
            "lean": lean,
            "veracity": veracity == "true",
            "likes": rng.randint(4000, 90000),
            "comments": rng.randint(80, 2400)})
    FEED.write_text(json.dumps({"items": items}, indent=1), encoding="utf-8")
    print(f"{len(items)} clips -> {FEED}", file=sys.stderr)


main()
