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
    base, ig_id = account_target(token)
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


def account_target(token):
    """Return (API host, Instagram account id or 'me') for this token.
    Instagram-login tokens use graph.instagram.com and /me.
    Unified-login (system user) tokens use graph.facebook.com and the Instagram account id."""
    if token not in _targets:
        if token.startswith("IG"):
            _targets[token] = (IG_API, "me")
        else:
            q = urllib.parse.urlencode({"access_token": token, "fields": "id,username"})
            try:
                data = json.loads(http(f"{FB_API}/me/assigned_instagram_accounts?{q}"))["data"]
            except urllib.error.HTTPError:
                data = []
            if data:
                _targets[token] = (FB_API, data[0]["id"])
            else:  # unknown token type: fall back to Instagram login host
                _targets[token] = (IG_API, "me")
    return _targets[token]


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
        elif item["mime"].startswith(IMAGE_MIMES + VIDEO_MIMES) or re.search(r"\.(jpe?g|png|heic|webp|mp4|mov|m4v)$", item["name"], re.I):
            files.append(item)
    return files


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


def build_caption(state, acc, captions, item, video, required_tags):
    c = captions
    product = product_of(item, c)
    p = c.get("products", {}).get(product, {})
    hooks = c["hooks"] + (c["video_hooks"] if video else [])
    tag_pool = p.get("hashtag_sets") or c["hashtag_sets"]
    if p.get("bodies") and random.random() < 0.6:  # mostly talk about the product shown
        body = draw(state, f"bodies_{product}", p["bodies"])
    else:
        body = draw(state, "bodies", c["bodies"])
    tags = list(required_tags)
    for t in draw(state, f"hashtags_{product or 'general'}", tag_pool).split():
        if t not in tags:
            tags.append(t)
    parts = [
        draw(state, "hooks_v" if video else "hooks", hooks),
        body,
        draw(state, "cta", c["cta"]).format(**acc.get("contact", {})),
        " ".join(tags[:5]),  # exactly 5: the 2 required + 3 for the product
    ]
    return "\n\n".join(p for p in parts if p.strip())[:2200]


# ---------------------------------------------------------------- media prep
def prepare(item, account):
    """Download from Drive and convert. Returns local path of the Instagram-ready file."""
    WORK.mkdir(exist_ok=True)
    src = WORK / f"src_{item['id']}"
    src.write_bytes(http(drive_download_url(item["id"]), timeout=600))
    if src.stat().st_size < 2000 and b"<html" in src.read_bytes()[:500].lower():
        raise RuntimeError("Drive returned a web page instead of the file. Is the folder shared 'Anyone with the link'?")
    if is_video(item):
        out = WORK / f"{account}_{item['id']}.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
            "-vf", "scale='min(1080,iw)':-2,fps=30", "-c:v", "libx264", "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-crf", "21", "-maxrate", "20M", "-bufsize", "40M",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", "-t", "900",
            "-movflags", "+faststart", str(out)], check=True)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    captions = json.loads((ROOT / "captions.json").read_text(encoding="utf-8"))

    files = list_drive(cfg["drive_folder_id"])
    print(f"Drive: {len(files)} photos/videos found")
    jobs = []
    for idx, (account, acc) in enumerate(cfg["accounts"].items()):
        if args.account and account != args.account:
            continue
        if not args.dry_run and not os.environ.get(acc["token_env"]):
            print(f"[{account}] no token ({acc['token_env']}) yet - skipped")
            continue
        state = load_state(account)
        item = pick(files, state, reverse=idx % 2 == 1, repeat_after_days=cfg.get("repeat_after_days", 7))
        if not item:
            print(f"[{account}] nothing new to post (all files used in the last "
                  f"{cfg.get('repeat_after_days', 7)} days) - add more to Drive. Skipped.")
            continue
        video = is_video(item)
        caption = build_caption(state, acc, captions, item, video, cfg.get("required_hashtags", []))
        print(f"[{account}] {'REEL' if video else 'PHOTO'}: {item['folder']}/{item['name']} (product: {product_of(item, captions) or 'general'})\n--- caption ---\n{caption}\n---------------")
        jobs.append((account, acc, state, item, video, caption))

    if args.dry_run or not jobs:
        return

    failed = False
    ready = []
    for job in jobs:
        try:
            ready.append((*job, prepare(job[3], job[0])))
        except Exception as e:
            failed = True
            print(f"[{job[0]}] FAILED to download/convert {job[3]['name']}: {e}", file=sys.stderr)
    hosted = host_on_media_branch([r[-1] for r in ready]) if ready else {}

    for account, acc, state, item, video, caption, path in ready:
        try:
            token = os.environ.get(acc["token_env"]) or ""
            if not token:
                raise RuntimeError(f"missing secret {acc['token_env']}")
            media_id = publish(token, [hosted[path], drive_download_url(item["id"])], caption, video)
            state["posted"].setdefault(item["id"], []).append(now().isoformat(timespec="seconds"))
            save_state(account, state)
            print(f"[{account}] PUBLISHED {item['name']} (media id {media_id})")
        except Exception as e:
            failed = True
            print(f"[{account}] FAILED: {e}", file=sys.stderr)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
