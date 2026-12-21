"""Auto-post the next photo or video from a public Google Drive folder to each Instagram account,
using the official Instagram API (Instagram API with Instagram Login, graph.instagram.com).

Usage:
    python post.py                  # one post on every account in config.json
    python post.py --account popahair_vietnam
    python post.py --dry-run        # list Drive, pick media, write captions; post nothing

Flow for each run (GitHub Actions runs it 3 times a day):
  1. List every file in the Drive folder (and its subfolders). The folder must be shared
     "Anyone with the link".
  2. For each account pick a file it has never posted (or, when all are used, the one posted
     longest ago, but only if that was at least `repeat_after_days` days ago). Otherwise skip.
  3. Download it, convert it to what Instagram accepts (JPEG photo / H.264 MP4 Reel),
     put it on the repo's `media` branch so Instagram can fetch it by URL.
  4. Create the container, wait until Instagram has processed it, publish.
  5. Save history in state/<account>.json so nothing repeats too soon.
Captions come from captions.json, drawn like a shuffled deck so lines do not repeat
until the whole pool has been used.
"""
import argparse
import html
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "_work"
IG_API = "https://graph.instagram.com/v23.0"   # Instagram User token (starts with "IG")
FB_API = "https://graph.facebook.com/v27.0"    # Unified login / system-user token
UA = {"User-Agent": "Mozilla/5.0 (autopost)"}
IMAGE_MIMES = ("image/",)
VIDEO_MIMES = ("video/",)


# ---------------------------------------------------------------- helpers
def http(url, data=None, method=None, timeout=120):
    req = urllib.request.Request(url, data=data, method=method, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def api(method, path, params):
    """`path` may start with "me/": it is rewritten to the right account for the token type."""
    token = params["access_token"]
    base, ig_id = account_target(token, CURRENT_ACCOUNT)
    if path.startswith("me/"):
        path = f"{ig_id}/{path[3:]}"
    body = urllib.parse.urlencode(params)
    try:
        if method == "GET":
            raw = http(f"{base}/{path}?{body}")
        else:
            raw = http(f"{base}/{path}", data=body.encode(), method="POST")
        return json.loads(raw)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Instagram API error {e.code}: {e.read().decode()[:500]}") from None


_targets = {}


class TokenError(RuntimeError):
    """The account's token is not accepted: no file is to blame."""


def token_for(acc):
    """The account's token: its own env variable, or the same name inside ALL_SECRETS (JSON of every
    repository secret, so a new account only needs a new secret, no workflow change)."""
    name = acc["token_env"]
    if os.environ.get(name):
        return os.environ[name]
    try:
        return json.loads(os.environ.get("ALL_SECRETS") or "{}").get(name, "")
    except ValueError:
        return ""


CURRENT_ACCOUNT = None  # Instagram username being posted to (one token can reach several accounts)


def account_target(token, username=None):
    """Return (API host, Instagram account id or 'me') for this token.
    Instagram-login tokens use graph.instagram.com and /me.
    Unified-login (system user) tokens use graph.facebook.com and the Instagram account id."""
    key = (token, username)
    if key not in _targets:
        if token.startswith("IG"):
            _targets[key] = (IG_API, "me")
        else:
            q = urllib.parse.urlencode({"access_token": token, "fields": "id,username"})
            try:
                data = json.loads(http(f"{FB_API}/me/assigned_instagram_accounts?{q}"))["data"]
            except urllib.error.HTTPError as e:
                raise TokenError(
                    "Token rejected by Facebook (make a new token in Meta Business > System users, "
                    f"then update the GitHub secret): {e.code} {e.read().decode()[:400]}") from None
            if not data:
                raise TokenError("Token works but no Instagram account is assigned to it "
                                   "(Meta Business > System users > Assign assets)")
            match = [d for d in data if username and d.get("username", "").lower() == username.lower()]
            if username and not match:
                raise TokenError(f"Token can reach {[d.get('username') for d in data]} but not @{username} "
                                 "(Meta Business > System users > Assign assets)")
            _targets[key] = (FB_API, (match or data)[0]["id"])
    return _targets[key]


def now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- Google Drive
def list_drive(folder_id, depth=0, folder_path=""):
    """Return [{id, name, mime, folder}] for every file in a public folder, subfolders included."""
    page = http(f"https://drive.google.com/embeddedfolderview?id={folder_id}").decode("utf-8", "replace")
    files = []
    for block in page.split('<div class="flip-entry"')[1:]:
        fid = re.search(r'id="entry-([\w-]+)"', block)
        name = re.search(r'flip-entry-title">([^<]*)<', block)
        mime = re.search(r"/type/([\w.+-]+/[\w.+-]+)", block)
        if not fid or not name:
            continue
        item = {"id": fid.group(1), "name": html.unescape(name.group(1)), "mime": mime.group(1) if mime else "",
                "folder": folder_path}
        if "folder" in item["mime"] or "/drive/folders/" in block:
            if depth < 3:
                files += list_drive(item["id"], depth + 1, f"{folder_path}/{item['name']}")
        elif item["mime"].startswith(IMAGE_MIMES + VIDEO_MIMES) or re.search(r"\.(jpe?g|png|heic|webp|mp4|mov|m4v|mp3|m4a|wav)$", item["name"], re.I) \
                or item["mime"].startswith("audio/"):
            files.append(item)
    return files


def is_music(item):
    return "music" in item.get("folder", "").lower() or item["mime"].startswith("audio/") \
        or bool(re.search(r"\.(mp3|m4a|wav)$", item["name"], re.I))


def drive_download_url(file_id):
    return f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"


def is_video(item):
    return item["mime"].startswith(VIDEO_MIMES) or bool(re.search(r"\.(mp4|mov|m4v)$", item["name"], re.I))


# ---------------------------------------------------------------- state
def load_state(account):
    p = ROOT / "state" / f"{account}.json"
    return json.loads(p.read_text()) if p.exists() else {"posted": {}, "decks": {}}


def save_state(account, state):
    (ROOT / "state").mkdir(exist_ok=True)
    (ROOT / "state" / f"{account}.json").write_text(json.dumps(state, indent=1, ensure_ascii=False))


def pick(files, state, reverse, repeat_after_days):
    order = list(reversed(files)) if reverse else list(files)
    fresh = [f for f in order if f["id"] not in state["posted"]]
    if fresh:
        return fresh[0]
    oldest = sorted(order, key=lambda f: state["posted"][f["id"]][-1])
    if oldest:
        last = datetime.fromisoformat(state["posted"][oldest[0]["id"]][-1])
        if now() - last >= timedelta(days=repeat_after_days):
            return oldest[0]
    return None


def pick_group(files, state, n, reverse, repeat_after_days, captions):
    """Pick up to n files of the SAME product for one montage Reel: unused files first,
    then files last used more than repeat_after_days ago."""
    first = pick(files, state, reverse, repeat_after_days)
    if not first:
        return []
    product, texture = product_of(first, captions), texture_of(first)
    same = [f for f in files if product_of(f, captions) == product and texture_of(f) == texture
            and f["id"] != first["id"]]
    order = list(reversed(same)) if reverse else same
    fresh = [f for f in order if f["id"] not in state["posted"]]
    old_ok = [f for f in sorted((f for f in order if f["id"] in state["posted"]),
                                key=lambda f: state["posted"][f["id"]][-1])
              if now() - datetime.fromisoformat(state["posted"][f["id"]][-1]) >= timedelta(days=repeat_after_days)]
    return [first] + (fresh + old_ok)[: n - 1]


# ---------------------------------------------------------------- captions
def draw(state, key, pool):
    """Take the next item of a shuffled deck; reshuffle only when the deck is empty."""
    deck = [i for i in state["decks"].get(key, []) if i < len(pool)]
    if not deck:
        deck = list(range(len(pool)))
        random.shuffle(deck)
    i = deck.pop()
    state["decks"][key] = deck
    return pool[i]


def product_of(item, captions):
    """Which product is in this file? Decided by the Drive subfolder name, else the file name."""
    for text in (item.get("folder", ""), item["name"]):
        text = text.lower()
        for product, p in captions.get("products", {}).items():
            if any(k in text for k in p["keywords"]):
                return product
    return None


# Words that tie a sentence or hashtag to one product / one hair texture.
PRODUCT_WORDS = {"wig": ["wig", "glueless", "bob ", "cap size", "in minutes", "leave out", "leave-out",
                         "put it on", "out of the box", "straps", " unit"], "bundle": ["bundle", "weft", "sew-in", "sewin", "weave"],
                 "closure_frontal": ["closure", "frontal"]}
TEXTURES = [  # (texture, folder/file-name keywords, words in text) - checked in this order
    ("deepwave", ["deep wave", "deepwave", "deep-wave"], ["deep wave", "deepwave"]),
    ("curly", ["curly", "curl", "kinky", "xoan"], ["curl", "kinky"]),
    ("wave", ["body wave", "bodywave", "wave", "wavy", "song", "gon"], ["body wave", "bodywave", "wavy", "wave"]),
    ("straight", ["bone straight", "straight", "thang", "thẳng"], ["straight"]),
]
TEXTURE_TAGS = {
    "straight": ["#bonestraight", "#straighthair", "#silkystraight"],
    "wave": ["#bodywave", "#wavyhair", "#bodywavehair"],
    "deepwave": ["#deepwave", "#deepwavehair", "#wavyhair"],
    "curly": ["#curlyhair", "#curlyhumanhair", "#kinkycurly"],
}
TEXTURE_NAME = {"straight": "Bone Straight", "wave": "Body Wave", "deepwave": "Deep Wave", "curly": "Curly"}


def texture_of(item):
    """Hair texture from the Drive folder path or file name (e.g. Hair Bundle/Body Wave/clip.mp4)."""
    text = (item.get("folder", "") + "/" + item["name"]).lower().replace("_", " ")
    for texture, keys, _ in TEXTURES:
        if any(k in text for k in keys):
            return texture
    return None


def fits(text, product, texture):
    """True if a sentence/hashtag never names a different product or hair texture than the one shown."""
    t = text.lower()
    for prod, words in PRODUCT_WORDS.items():
        if prod != product and any(w in t for w in words):
            return False
    if product in ("bundle", None) and any(w in t for w in ("lace", "hairline", "pre-plucked")):
        return False
    found = [tex for tex, _, words in TEXTURES if any(w in t for w in words)]
    if "deepwave" in found and "wave" in found:
        found.remove("wave")  # "deep wave" also contains "wave"
    return all(tex == texture for tex in found)


def build_caption(state, acc, captions, item, video, required_tags):
    c = captions
    product = product_of(item, c)
    texture = texture_of(item)
    p = c.get("products", {}).get(product, {})
    key = f"{product or 'general'}_{texture or 'any'}"

    def pick_from(name, pool):
        ok = [x for x in pool if fits(x, product, texture)]
        return draw(state, f"{name}_{key}", ok) if ok else ""

    hooks = c["hooks"] + (c["video_hooks"] if video else []) + p.get("hooks", [])
    body = ""
    if p.get("bodies") and random.random() < 0.6:  # mostly talk about the product shown
        body = pick_from("bodies_p", p["bodies"])
    body = body or pick_from("bodies", c["bodies"])
    # Hashtags: exactly 5 = the 2 required + texture tag (if known) + product tags, none that contradict.
    tags = list(required_tags)
    if texture:
        tags.append(draw(state, f"textag_{texture}", TEXTURE_TAGS[texture]))
    pool = p.get("hashtag_sets") or c["hashtag_sets"]
    extra = [t for t in " ".join(pool).split() if fits(t, product, texture) and t not in tags]
    random.shuffle(extra)
    for t in extra:
        if len(tags) >= 5:
            break
        tags.append(t)
    parts = [
        pick_from("hooks_v" if video else "hooks", hooks),
        body,
        draw(state, "cta", c["cta"]).format(**acc.get("contact", {})),
        " ".join(tags[:5]),
    ]
    return "\n\n".join(x for x in parts if x.strip())[:2200]


# ---------------------------------------------------------------- media prep
def has_audio(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return bool(r.stdout.strip())


FONT_URLS = {  # free Google Fonts (OFL), downloaded once per run
    "display": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    "serif": "https://raw.githubusercontent.com/google/fonts/main/ofl/dmserifdisplay/DMSerifDisplay-Italic.ttf",
    "sans": "https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/Poppins-SemiBold.ttf",
}
FALLBACK_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
GOLD = "0xF1D08A"
PRODUCT_LABEL = {"wig": "Human Hair Wigs", "bundle": "Raw Hair Bundles", "closure_frontal": "HD Lace Closure & Frontal"}


def fonts():
    out = {}
    for key, url in FONT_URLS.items():
        path = WORK / f"font_{key}.ttf"
        if not path.exists():
            try:
                path.write_bytes(http(url))
            except Exception:
                path = Path(FALLBACK_FONT)
        out[key] = path
    return out


def plain(text):
    """Drop emojis/symbols the video fonts cannot draw."""
    return re.sub(r"[^\w\s.,!?&'%:+-]", "", text).strip()


def wrap(text, width=16):
    lines, line = [], ""
    for w in text.split():
        if len(line) + len(w) + 1 > width and line:
            lines.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    return lines + [line] if line else lines


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def text_filter(overlay, account, dur):
    """Colour grade + animated text layers + end card. Returns ',filter,filter...' for -vf."""
    grade = ",eq=contrast=1.06:saturation=1.10:brightness=0.01,unsharp=5:5:0.5"
    if not overlay:
        return grade
    f = fonts()
    n = [0]

    def text(txt, font, size, color, y, enable, extra=""):
        n[0] += 1
        tf = WORK / f"txt_{account}_{n[0]}.txt"
        tf.write_text(txt, encoding="utf-8")
        return (f"drawtext=fontfile={f[font]}:textfile={tf}:fontsize={size}:fontcolor={color}:"
                f"shadowcolor=black@0.55:shadowx=2:shadowy=3:x=(w-text_w)/2:y={y}:enable='{enable}'{extra}")

    end_card = dur >= 6
    end_at = dur - 2.5 if end_card else 10 ** 6
    parts = []
    # 1) Hook: big condensed headline, fades in and out during the first 5 seconds
    if overlay.get("hook"):
        parts.append("drawbox=x=0:y=0:w=iw:h=ih*0.32:color=black@0.22:t=fill:enable='lt(t,5)'")
        fade = ":alpha='if(lt(t,0.3),0,if(lt(t,0.7),(t-0.3)/0.4,if(lt(t,4.5),1,max(0,(5-t)/0.5))))'"
        for i, line in enumerate(wrap(overlay["hook"].upper(), 16)[:3]):
            parts.append(text(line, "display", "w/10", "white", f"h*0.09+{i}*w/9", "lt(t,5)", fade))
    # 2) Product name: elegant gold italic with a thin gold rule underneath
    if overlay.get("label"):
        show = f"between(t,1,{end_at:.2f})"
        parts.append(text(overlay["label"], "serif", "w/14", GOLD, "h*0.70", show))
        parts.append(f"drawbox=x=iw*0.42:y=ih*0.70+iw/11:w=iw*0.16:h=3:color={GOLD}:t=fill:enable='{show}'")
    # 3) Brand signature at the bottom, always on
    if overlay.get("brand"):
        parts.append(text(overlay["brand"], "sans", "w/30", "white@0.92", "h*0.885", f"lt(t,{end_at:.2f})"))
    # 4) End card: last 2.5 s, darkened frame with a call to action
    if end_card:
        e = f"gte(t,{end_at:.2f})"
        parts.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.55:t=fill:enable='{e}'")
        lines = overlay.get("end_lines")
        if lines:  # company info card: first line big, the rest smaller (e.g. WhatsApp number)
            parts.append(text(lines[0], "display", "w/11", "white", "h*0.36", e))
            styles = [("sans", "w/18", GOLD), ("sans", "w/22", "white"), ("serif", "w/22", "white")]
            for i, line in enumerate(lines[1:4]):
                font, size, color = styles[i]
                parts.append(text(line, font, size, color, f"h*0.36+w/7+{i}*w/11", e))
        else:
            parts.append(text("DM US TO ORDER", "display", "w/10", "white", "h*0.40", e))
            parts.append(text(f"@{account}", "sans", "w/22", "white", "h*0.40+w/7", e))
            parts.append(text("Worldwide shipping  |  Factory price", "serif", "w/20", GOLD, "h*0.40+w/4.3", e))
    return grade + "," + ",".join(parts)


def prepare(item, account, music=None, overlay=None):
    """Download from Drive and convert. Returns local path of the Instagram-ready file."""
    WORK.mkdir(exist_ok=True)
    src = WORK / f"src_{item['id']}"
    src.write_bytes(http(drive_download_url(item["id"]), timeout=600))
    if src.stat().st_size < 2000 and b"<html" in src.read_bytes()[:500].lower():
        raise RuntimeError("Drive returned a web page instead of the file. Is the folder shared 'Anyone with the link'?")
    if is_video(item):
        out = WORK / f"{account}_{item['id']}.mp4"
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)]
        audio = ["-map", "0:v:0", "-map", "0:a:0?"]
        if music:  # background music from the Drive "Music" folder; original sound kept quietly
            mpath = WORK / f"music_{music['id']}"
            if not mpath.exists():
                mpath.write_bytes(http(drive_download_url(music["id"]), timeout=300))
            cmd += ["-stream_loop", "-1", "-i", str(mpath)]
            if has_audio(src):
                cmd += ["-filter_complex", "[0:a]volume=0.25[a0];[1:a]volume=0.9[a1];[a0][a1]amix=inputs=2:duration=first[a]"]
                audio = ["-map", "0:v:0", "-map", "[a]"]
            else:
                audio = ["-map", "0:v:0", "-map", "1:a:0", "-shortest"]
            print(f"[{account}] music: {music['name']}")
        cmd += audio + [
            "-vf", "scale='min(1080,iw)':-2,fps=30" + text_filter(overlay, account, duration(src)), "-c:v", "libx264", "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-crf", "21", "-maxrate", "20M", "-bufsize", "40M",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", "-t", "900",
            "-movflags", "+faststart", str(out)]
        subprocess.run(cmd, check=True)
    else:
        from PIL import Image, ImageOps
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
        w, h = im.size
        ratio = w / h
        if ratio < 0.8:  # too tall: crop to 4:5
            nh = int(w / 0.8)
            top = (h - nh) // 2
            im = im.crop((0, top, w, top + nh))
        elif ratio > 1.91:  # too wide: crop to 1.91:1
            nw = int(h * 1.91)
            left = (w - nw) // 2
            im = im.crop((left, 0, left + nw, h))
        if im.width > 1440:
            im = im.resize((1440, round(im.height * 1440 / im.width)))
        out = WORK / f"{account}_{item['id']}.jpg"
        im.save(out, "JPEG", quality=92)
    src.unlink()
    return out


def download(item):
    WORK.mkdir(exist_ok=True)
    src = WORK / f"src_{item['id']}"
    if not src.exists():
        src.write_bytes(http(drive_download_url(item["id"]), timeout=600))
        if src.stat().st_size < 2000 and b"<html" in src.read_bytes()[:500].lower():
            src.unlink()
            raise RuntimeError("Drive returned a web page instead of the file. Is the folder shared 'Anyone with the link'?")
    return src


SEG = 3.2      # seconds per clip/photo in a montage
FADE = 0.45    # transition length
FRAME = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30,format=yuv420p"


def beats_of(path, max_seconds=90):
    """Find the beat times (seconds) of a music file. Pure Python: energy onsets + autocorrelation tempo."""
    from array import array
    import math
    sr, hop = 11025, 256
    raw = subprocess.run(["ffmpeg", "-v", "error", "-t", str(max_seconds), "-i", str(path), "-f", "s16le",
                          "-ac", "1", "-ar", str(sr), "-"], capture_output=True).stdout
    pcm = array("h")
    pcm.frombytes(raw[: len(raw) // 2 * 2])
    n = len(pcm) // hop
    if n < 200:
        return []
    energy = []
    for f in range(n):
        seg = pcm[f * hop:(f + 1) * hop]
        energy.append(math.log(1e-3 + sum(x * x for x in seg[::2]) / len(seg)))
    onset = [0.0] + [max(0.0, energy[i] - energy[i - 1]) for i in range(1, n)]
    fps = sr / hop
    def ac(lag):
        return sum(onset[i] * onset[i + lag] for i in range(n - lag)) / (n - lag)

    lags = range(int(fps * 60 / 180), int(fps * 60 / 70) + 2)  # 70-180 BPM
    scores = {lag: ac(lag) for lag in lags}
    best_lag = max(list(lags)[1:-1], key=lambda l: scores[l])
    a, b, c = scores[best_lag - 1], scores[best_lag], scores[best_lag + 1]
    shift = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) else 0.0
    period = best_lag + max(-0.5, min(0.5, shift))  # sub-frame precision, so cuts don't drift
    count = int((n - 1) / period)

    def score(p):
        return sum(onset[int(round(p + j * period))] for j in range(count) if p + j * period < n - 1)

    phase = max((x / 4 for x in range(int(period * 4))), key=score)
    return [(phase + j * period) / fps for j in range(count) if phase + j * period < n - 1]


def beat_cuts(music_path, k):
    """Plan k cuts on the beat: returns (music start second, [cut times from 0], beat period)."""
    beats = beats_of(music_path)
    if len(beats) < 8:
        return None
    period = beats[1] - beats[0]
    dur = duration(music_path)
    start_min = min(8.0, dur * 0.15)  # skip a quiet intro
    i0 = next((i for i, b in enumerate(beats) if b >= start_min), 0)
    per = max(2, round(2.8 / period / 2) * 2)  # 2, 4, 6... beats per clip, about 3 s each
    idx = [i0 + per * j for j in range(k + 1)]
    if idx[-1] >= len(beats):
        i0, idx = 0, [per * j for j in range(k + 1)]
        if idx[-1] >= len(beats):
            return None
    t0 = beats[idx[0]]
    return t0, [beats[i] - t0 for i in idx], period


def analyze(src):
    """Score every 0.25 s of a video: sharp, well-lit, steady footage scores high (0..1).
    Returns (times, scores, scene_cut_times)."""
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf",
                          "fps=4,scale=270:-2,blurdetect=block_width=32:block_height=32,scdet=threshold=100,"
                          "signalstats,metadata=print:file=-", "-an", "-f", "null", "-"],
                         capture_output=True, text=True).stdout
    rows, cur = [], None
    for line in out.splitlines():
        if line.startswith("frame:"):
            m = re.search(r"pts_time:([\d.]+)", line)
            cur = {"t": float(m.group(1)) if m else len(rows) / 4}
            rows.append(cur)
        elif cur is not None and "=" in line:
            k, v = line.strip().split("=", 1)
            try:
                val = float(v)
            except ValueError:
                continue
            if val != val:  # NaN, e.g. blur of a black frame: treat as worst
                val = 1e3 if k.endswith("blur") else 0.0
            cur[k.split(".")[-1]] = val
    if not rows:
        return [], [], []

    def norm(vals):
        lo, hi = min(vals), max(vals)
        return [(v - lo) / (hi - lo) if hi > lo else 0.5 for v in vals]

    # blurdetect: about 3-6 for sharp footage, 15+ for out-of-focus frames
    sharp = [max(0.0, min(1.0, (13 - r.get("blur", 5)) / 9)) for r in rows]
    motion = norm([r.get("mafd", 0) for r in rows])
    mid = sorted(motion)[len(motion) // 2]
    scores = []
    for r, sh, mo in zip(rows, sharp, motion):
        y = r.get("YAVG", 128)
        light = 1.0 if 45 <= y <= 220 else 0.05           # too dark / blown out
        steady = 1.0 - min(1.0, abs(mo - mid) * 1.2)       # avoid shaky whips and frozen frames
        scores.append(light * (0.65 * sh + 0.35 * steady))
    cuts = [r["t"] for r in rows if r.get("score", 0) > 12]
    return [r["t"] for r in rows], scores, cuts


def best_window(src, length):
    """Start time of the best `length`-second stretch: highest average score, no scene cut inside."""
    times, scores, cuts = analyze(src)
    d = duration(src)
    if not times or d <= length + 0.3:
        return 0.0
    w = max(1, int(length * 4))
    best, best_t = -1.0, 0.0
    for i in range(0, len(times) - w + 1):
        t0, t1 = times[i], times[i] + length
        if t0 < 0.3 or t1 > d - 0.2:
            continue
        if any(t0 < c < t1 for c in cuts):
            continue
        avg = sum(scores[i:i + w]) / w
        if avg > best:
            best, best_t = avg, t0
    return best_t


def keep_plan(src, max_seconds):
    """For a long video: keep everything worth seeing, drop blurry/dark/frozen bits, cap the length.
    Returns a list of (start, end) pieces in original order."""
    times, scores, _ = analyze(src)
    d = duration(src)
    if not times:
        return [(0.0, min(d, max_seconds))]
    win = 2  # 0.5 s windows
    wins = []
    for i in range(0, len(times), win):
        sc = scores[i:i + win]
        wins.append([times[i], min(d, times[i] + 0.5), sum(sc) / len(sc), True])
    ranked = sorted(s for *_, s, _ in wins)
    floor = min(0.45, ranked[len(ranked) // 2])  # blurry, dark or frozen (never more than half the video)
    for wd in wins:
        if wd[2] < floor:
            wd[3] = False
    kept = [wd for wd in wins if wd[3]]
    while sum(e - b for b, e, *_ in kept) > max_seconds and kept:  # too long: drop the weakest bits
        kept.remove(min(kept, key=lambda wd: wd[2]))
    pieces = []
    for b, e, *_ in sorted(kept):
        if pieces and b - pieces[-1][1] < 0.3:
            pieces[-1][1] = e
        else:
            pieces.append([b, e])
    pieces = [(b, e) for b, e in pieces if e - b >= 1.0]
    return pieces or [(0.0, min(d, max_seconds))]


def make_feature(item, account, music=None, overlay=None, max_seconds=40):
    """One long video kept almost whole: weak bits removed, music + text + grade added."""
    src = download(item)
    pieces = keep_plan(src, max_seconds)
    total = sum(e - b for b, e in pieces)
    print(f"[{account}] feature edit of {item['name']}: kept {total:.1f}s of {duration(src):.1f}s in {len(pieces)} piece(s)")
    out = WORK / f"{account}_feature_{item['id']}.mp4"
    has_a = has_audio(src)
    parts = []
    for i, (b, e) in enumerate(pieces):
        parts.append(f"[0:v]trim={b:.3f}:{e:.3f},setpts=PTS-STARTPTS,{FRAME}[v{i}]")
        if has_a:
            parts.append(f"[0:a]atrim={b:.3f}:{e:.3f},asetpts=PTS-STARTPTS[a{i}]")
    n = len(pieces)
    if has_a:
        parts.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
    else:
        parts.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vc]")
    parts.append("[vc]null" + text_filter(overlay, account, total) + "[v]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)]
    if music:
        mpath = WORK / f"music_{music['id']}"
        if not mpath.exists():
            mpath.write_bytes(http(drive_download_url(music["id"]), timeout=300))
        cmd += ["-stream_loop", "-1", "-i", str(mpath)]
        print(f"[{account}] music: {music['name']}")
        if has_a:
            parts.append("[ac]volume=0.3[o];[1:a]volume=0.9[m];[o][m]amix=inputs=2:duration=first[am]")
        else:
            parts.append("[1:a]anull[am]")
        parts.append(f"[am]atrim=0:{total:.3f},afade=t=out:st={max(0, total - 1.2):.3f}:d=1.2[a]")
        amap = "[a]"
    else:
        amap = "[ac]" if has_a else None
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"] + (["-map", amap] if amap else [])
    cmd += ["-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-crf", "20", "-maxrate", "20M",
            "-bufsize", "40M", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return out


def make_segment(item, i, account, seg=SEG):
    """Turn one Drive video or photo into a seg-second 1080x1920 silent clip."""
    SEG = seg
    src = download(item)
    out = WORK / f"seg_{account}_{i}.mp4"
    enc = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(out)]
    if is_video(item):
        d = duration(src)
        start = best_window(src, SEG)  # the sharpest, steadiest stretch with the product clearly visible
        loop = ["-stream_loop", "-1"] if d < SEG + 0.2 else []
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error"] + loop + ["-ss", f"{start:.2f}", "-i", str(src),
                        "-t", str(SEG), "-vf", FRAME] + enc, check=True)
    else:
        from PIL import Image, ImageOps
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        jpg = WORK / f"img_{item['id']}.jpg"
        ImageOps.exif_transpose(Image.open(src)).convert("RGB").save(jpg, "JPEG", quality=95)
        frames = int(SEG * 30)
        zoom_in = i % 2 == 0  # alternate slow zoom in / zoom out (Ken Burns)
        z = f"1+0.10*on/{frames}" if zoom_in else f"1.10-0.10*on/{frames}"
        vf = ("scale=2160:3840:force_original_aspect_ratio=increase,crop=2160:3840,"
              f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30,setsar=1,format=yuv420p")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(jpg), "-t", str(SEG),
                        "-vf", vf] + enc, check=True)
    return out


def make_montage(items, account, music=None, overlay=None):
    """Edit several Drive videos/photos into one Reel: clips cut on the music beat + transitions + text."""
    WORK.mkdir(exist_ok=True)
    k = len(items)
    mpath, plan = None, None
    if music:
        mpath = WORK / f"music_{music['id']}"
        if not mpath.exists():
            mpath.write_bytes(http(drive_download_url(music["id"]), timeout=300))
        plan = beat_cuts(mpath, k)
        print(f"[{account}] music: {music['name']}" + (f" (beat {60 / plan[2]:.0f} BPM, cuts on the beat)" if plan else ""))
    fade = 0.12 if plan else FADE
    if plan:
        music_start, cuts, _ = plan
    else:
        music_start, cuts = 0.0, [i * (SEG - FADE) for i in range(k)] + [k * SEG - (k - 1) * FADE]
    # segment i starts at s_i in the final video and runs until the next cut (+ the transition overlap)
    starts = [0.0] + [cuts[i] - fade for i in range(1, k)]
    lengths = [cuts[i + 1] - starts[i] for i in range(k)]
    total = cuts[-1]
    segs = [make_segment(it, i, account, lengths[i]) for i, it in enumerate(items)]
    out = WORK / f"{account}_montage_{items[0]['id']}.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for sg in segs:
        cmd += ["-i", str(sg)]
    if mpath:
        cmd += ["-ss", f"{music_start:.3f}", "-i", str(mpath)]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    chain, last = [], "[0:v]"
    transitions = ["fade"] if plan else ["fade", "smoothleft", "slideup", "circleopen", "fadeblack", "smoothup"]
    for i in range(1, k):
        tag = f"[x{i}]"
        chain.append(f"{last}[{i}:v]xfade=transition={transitions[(i - 1) % len(transitions)]}:"
                     f"duration={fade}:offset={starts[i]:.3f}{tag}")
        last = tag
    chain.append(f"{last}null" + text_filter(overlay, account, total) + "[v]")
    chain.append(f"[{k}:a]atrim=0:{total:.3f},afade=t=in:d=0.3,afade=t=out:st={total - 1.2:.3f}:d=1.2[a]")
    cmd += ["-filter_complex", ";".join(chain), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-crf", "20",
            "-maxrate", "20M", "-bufsize", "40M", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return out


def host_on_media_branch(paths):
    """Force-push the prepared files to the `media` branch; return {path: public URL}."""
    repo = os.environ["GITHUB_REPOSITORY"]
    tmp = WORK / "media_repo"
    subprocess.run(["rm", "-rf", str(tmp)], check=True)
    tmp.mkdir(parents=True)
    git = lambda *a: subprocess.run(["git", "-C", str(tmp), *a], check=True, capture_output=True)
    git("init", "-q", "-b", "media")
    for p in paths:
        (tmp / p.name).write_bytes(p.read_bytes())
    git("add", ".")
    git("-c", "user.name=autopost-bot", "-c", "user.email=autopost-bot@users.noreply.github.com",
        "commit", "-q", "-m", "media for next post")
    remote = f"https://x-access-token:{os.environ['GITHUB_TOKEN']}@github.com/{repo}.git"
    git("push", "-q", "-f", remote, "media")
    time.sleep(10)  # let raw.githubusercontent.com see the new commit
    sha = subprocess.run(["git", "-C", str(tmp), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return {p: f"https://raw.githubusercontent.com/{repo}/{sha}/{p.name}" for p in paths}


# ---------------------------------------------------------------- publish
def publish(token, urls, caption, video):
    last_error = None
    for url in urls:  # try our converted copy first, then the original on Drive
        params = {"caption": caption, "access_token": token}
        if video:
            params.update(media_type="REELS", video_url=url, share_to_feed="true")
        else:
            params.update(image_url=url)
        try:
            cid = api("POST", "me/media", params)["id"]
        except RuntimeError as e:
            last_error = e
            continue
        for _ in range(60):  # up to 10 minutes for video processing
            st = api("GET", cid, {"fields": "status_code,status", "access_token": token})
            if st.get("status_code") == "FINISHED":
                return api("POST", "me/media_publish", {"creation_id": cid, "access_token": token})["id"]
            if st.get("status_code") in ("ERROR", "EXPIRED"):
                last_error = RuntimeError(f"Instagram could not process {url}: {st.get('status')}")
                break
            time.sleep(10)
        else:
            last_error = RuntimeError("Instagram processing timed out")
    raise last_error


def shrink_if_needed(path, limit_mb=90):
    """GitHub refuses files over 100 MB: re-encode at a lower bitrate if the Reel is too big."""
    size = path.stat().st_size / 1e6
    if size <= limit_mb:
        return path
    d = max(1.0, duration(path))
    kbps = int(limit_mb * 8000 / d * 0.9) - 128
    out = path.with_name(path.stem + "_small.mp4")
    print(f"video is {size:.0f} MB, re-encoding at {kbps} kbps")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-c:v", "libx264", "-b:v", f"{kbps}k",
                    "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)], check=True)
    return out


def post_one(account, acc, cfg, captions, files, music, state, idx, dry_run):
    """Pick, edit and publish one Reel. Raises on failure (caller marks the files and tries others)."""
    montage = cfg.get("montage", True)
    n = cfg.get("clips_per_reel", 4) if montage else 1
    items = pick_group(files, state, n, idx % 2 == 1, cfg.get("repeat_after_days", 7), captions)
    if not items:
        return None
    item = items[0]
    video = montage or is_video(item)
    caption = build_caption(state, acc, captions, item, video, cfg.get("required_hashtags", []))
    names = ", ".join(f"{it['folder']}/{it['name']}" for it in items)
    print(f"[{account}] {'REEL' if video else 'PHOTO'} from {len(items)} file(s): {names} "
          f"(product: {product_of(item, captions) or 'general'}, texture: {texture_of(item) or 'unknown'})"
          f"\n--- caption ---\n{caption}\n---------------")
    if dry_run:
        return items
    track = draw(state, "music", music) if (music and video) else None
    overlay = None
    if video and cfg.get("end_card_lines"):
        overlay = {"end_lines": [plain(x) for x in cfg["end_card_lines"] if plain(x)]}
    if video and cfg.get("video_text", True):
        hook = plain(caption.split("\n")[0])
        overlay = dict(overlay or {}, brand=cfg.get("brand_text", "POPAHAIR  VIETNAM"))
        if hook:
            overlay["hook"] = hook
        label = PRODUCT_LABEL.get(product_of(item, captions))
        tex = texture_of(item)
        if label and tex:
            label = f"{TEXTURE_NAME[tex]} " + label.replace("Human Hair ", "").replace("Raw Hair ", "")
        if label:
            overlay["label"] = label
    long_min = cfg.get("long_video_seconds", 8)
    try:
        if montage and is_video(item) and duration(download(item)) >= long_min:
            items[:] = [item]  # a long video gets its own Reel, nothing important cut away
            path = make_feature(item, account, track, overlay, cfg.get("max_reel_seconds", 40))
        elif montage:
            items[:] = [it for it in items if not (is_video(it) and duration(download(it)) >= long_min)]
            path = make_montage(items, account, track, overlay)
        else:
            path = prepare(item, account, track, overlay)
        path = shrink_if_needed(path)
        url = host_on_media_branch([path])[path]
        urls = [url] + ([] if montage else [drive_download_url(item["id"])])
        media_id = publish(token_for(acc), urls, caption, video)
    except Exception as e:
        e.items = list(items)
        raise
    for it in items:
        state["posted"].setdefault(it["id"], []).append(now().isoformat(timespec="seconds"))
    save_state(account, state)
    print(f"[{account}] PUBLISHED reel from {len(items)} file(s) (media id {media_id})")
    return items


def main():
    global CURRENT_ACCOUNT
    ap = argparse.ArgumentParser()
    ap.add_argument("--account")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    captions = json.loads((ROOT / "captions.json").read_text(encoding="utf-8"))

    everything = list_drive(cfg["drive_folder_id"])
    music = [f for f in everything if is_music(f)]
    files = [f for f in everything if not is_music(f)]
    print(f"Drive: {len(files)} photos/videos, {len(music)} music tracks found")
    published, errors = 0, 0
    for idx, (account, acc) in enumerate(cfg["accounts"].items()):
        if args.account and account != args.account:
            continue
        if not args.dry_run and not token_for(acc):
            print(f"[{account}] no token ({acc['token_env']}) yet - skipped")
            continue
        if not args.dry_run:
            try:  # check the token first, before any video work
                CURRENT_ACCOUNT = account
                account_target(token_for(acc), account)
            except Exception as e:
                errors += 1
                print(f"[{account}] TOKEN PROBLEM: {e}", file=sys.stderr)
                continue
        state = load_state(account)
        state.setdefault("failed", {})
        # A file that failed recently is skipped for 3 days, so one bad file never blocks the account.
        bad = {fid for fid, t in state["failed"].items()
               if now() - datetime.fromisoformat(t) < timedelta(days=3)}
        for attempt in range(3):
            usable = [f for f in files if f["id"] not in bad]
            try:
                items = post_one(account, acc, cfg, captions, usable, music, state, idx, args.dry_run)
                if items is None:
                    print(f"[{account}] nothing new to post (all files used in the last "
                          f"{cfg.get('repeat_after_days', 7)} days) - add more to Drive. Skipped.")
                else:
                    published += 1
                break
            except Exception as e:
                errors += 1
                failed_items = [] if isinstance(e, TokenError) else getattr(e, "items", [])
                print(f"[{account}] FAILED (attempt {attempt + 1}): {e}", file=sys.stderr)
                for it in failed_items[:1]:  # blame the main file, try another one
                    bad.add(it["id"])
                    state["failed"][it["id"]] = now().isoformat(timespec="seconds")
                    print(f"[{account}] skipping {it['folder']}/{it['name']} for 3 days", file=sys.stderr)
                save_state(account, state)
                if not failed_items:
                    break
    # Fail the run (red X in GitHub) only if nothing could be published at all.
    sys.exit(1 if errors and not published else 0)


if __name__ == "__main__":
    main()
