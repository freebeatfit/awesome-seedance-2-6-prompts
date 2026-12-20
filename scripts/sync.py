#!/usr/bin/env python3
import argparse
import hashlib
import json
import re
import subprocess
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
RAW = "https://raw.githubusercontent.com/"
FX = "https://api.fxtwitter.com/status/"
SISTER_PROMPTS_URLS = tuple(
    RAW + f"freebeatfit/{repo}/HEAD/data/prompts.json"
    for repo in ("awesome-seedance-2-prompts", "awesome-seedance-2-5-flash-prompts")
)
LAUNCH_DATE = "2026-12-18"
DEFAULT_FREEBEAT_FILMS_DIR = ROOT / "films"
FREEBEAT_VIDEO_BASE = "https://freebeat.ai/images/model-launch/seedance-2-6/examples"
DEFAULT_MODEL_TERMS = (
    "Seedance 2.6",
    "SD 2.6",
    "seedance-2.6",
)
MAX_PREVIEW_BYTES = 200_000
ID_RE = re.compile(r"^[a-z0-9-]{1,64}$")
POST_PATH = re.compile(r"/([A-Za-z0-9_]{1,15})/status/([0-9]+)(?:/.*)?")
EAST_ASIAN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
PROMPT_BLOCK = re.compile(r"===プロンプト開始===\s*(.*?)\s*===プロンプト終了===", re.S)
PROMPT_HEADER = re.compile(
    r"(?im)^[ \t]*(?:\*\*)?(?:[■※]?(?:(?:here(?:'s|’s| is) the |video |full )?prompts?(?:[ \t]+(?:below|here))?|提示[词詞]|(?:投入)?プロンプト(?:公開)?|프롬프트|---+[ \t]*prompt[ \t]*---+)(?:[（(][^）)\n]{1,30}[）)])?)"
    r"[ \t]*(?:\*\*)?(?:[!👇⬇↓️：:—–-]+[ \t]*(?:\*\*)?[ \t]*|$)"
)
LEADING_POINTER = re.compile(r"^[ \t]*[👇⬇↓️\ufe0f]+(?:[ \t]*\n)+")
REFS = re.compile(
    r"(?i)(?:@\s*(?:image|imagine|图|画像|video|audio|img)|[<\[{]+(?:image|img|video|audio|mixed)[ _]*\d"
    r"|\b(?:image|figure|video|audio|clip|photo|reference)[ _]*\d+\b"
    r"|\b(?:reference|uploaded|provided|character sheet|from the image|reference locks?|portrait reference|garment reference)\b|参考(?:图|视频|音频)|图\d|画像\d)"
)
IMAGE_START = re.compile(r"(?i)\b(?:start(?:ing)?|first|opening) frame\b|首帧|ファーストフレーム")
OTHER_REFERENCE = re.compile(r"(?i)@(?:video|audio)|\b(?:reference|uploaded) (?:video|audio)\b|参考(?:视频|音频)")
EDIT_RE = re.compile(
    r"(?i)\b(?:replace the .* in video|turn video \d|convert the .* scene to|edit video \d|extend video \d|continue (?:@?video ?\d)|change the .* in @?video ?\d|in @?video ?\d, change)\b"
    r"|视频编辑|替换原视频|删除<<<video"
)
WEB_LINK = re.compile(r"(?i)(?:https?://\S+|(?<![A-Za-z0-9_])www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
PRODUCT_PROMO = re.compile(
    r"(?i)\b(?:higgsfield|beatapi|apimodels|apiko|pollo\.ai|wavespeed|runwayml|pika\.art|kie\.ai|openart|seaart|freepik|dreamina|topview|picsart|renoise|muapi|varg\.ai|atlascloud|evolink|youmind|goodcase|capcut|craftypeak|peakime)\b"
)
RIVAL_CREATORS = frozenset({
    "higgsfield_ai", "higgsfield", "wavespeed_ai", "kling_ai", "runwayml", "pika_labs",
    "pollo_ai", "dreamina_ai", "capcutapp", "capcutapp_jp", "atlascloud_ai", "evolink_ai",
    "youmind_ai", "openart_ai", "freepik", "kie_ai", "krea_ai", "luma_ai",
    "hailuo_ai", "minimax__ai", "flovaai", "dzine_ai", "lovart_ai", "newtake_kr",
    "socialsight", "byteplusglobal",
})
# Maps source category slugs to this gallery's categories.
CATEGORIES = {
    "music-videos": ("music-video", "music-videos", "music-dance", "dance"),
    "action": ("action", "action-vfx", "scifi", "fantasy-scifi", "gameplay", "blender-previs"),
    "short-films": (
        "short-films", "short-film", "cinematic", "drama", "long-form", "long-take",
        "multi-shot-storytelling", "stories-and-characters", "horror",
    ),
    "animation": ("animation", "anime", "cinematic-animation", "fantasy"),
    "ads-fashion": ("advertising", "ad", "fashion", "product", "product-ads", "product-commercials", "ads-and-commerce"),
    "dialogue-comedy": ("dialogue", "dialogue-lip-sync", "dialogue-comedy", "comedy"),
    "everyday-life": ("everyday", "documentary", "documentary-lifestyle", "vlog", "vlog-lifestyle", "sfx-ambience"),
    "camera-effects": (
        "visual", "reference", "reference-edit-extend", "omni-reference", "camera-and-editing",
        "reference-control", "craft-timelapse", "style-physics-and-audio", "showcase", "comparison",
        "model-comparisons", "simulation",
    ),
    "more": (),
}
CATEGORY_BY_SOURCE = {
    source: category
    for category, keys in CATEGORIES.items()
    for source in ((*keys, category) if category != "more" else ())
}
LANGUAGES = {"zh": "zh-CN", "zh-cn": "zh-CN"}
MODES = {"t2v": "t2v", "i2v": "i2v", "omni-ref": "reference", "reference": "reference", "r2v": "reference", "edit": "edit", "extend": "edit"}
RATIOS = {(21, 9): "21:9", (16, 9): "16:9", (4, 3): "4:3", (1, 1): "1:1", (3, 4): "3:4", (9, 16): "9:16"}

# Freebeat's own showcase films ingested from benchmark RESULT.md when present.
FREEBEAT_FILMS = {
    "dialogue": ("Two coworkers trade jokes in a diner kitchen", "dialogue-comedy"),
    "dance": ("Hip-hop dancer hits every beat on a sunlit rooftop", "music-videos"),
    "product-ad": ("Amber perfume bottle surrounded by gold mist and ripples", "ads-fashion"),
    "action": ("FPV chase of a rally car through a desert canyon", "action"),
    "music-performance": ("Indie-soul singer performs on a twilight stage in 21:9", "music-videos"),
}


@dataclass(frozen=True)
class Candidate:
    post_url: str
    creator: str
    title: str
    category: str
    prompt: str = ""
    mode: str = ""
    language: str = ""
    from_post_text: bool = False
    media_hint: str = ""


def compile_model_matcher(terms=DEFAULT_MODEL_TERMS):
    patterns = []
    for term in terms:
        tokens = [re.escape(part) for part in re.split(r"[\s_-]+", term.strip()) if part]
        if tokens:
            patterns.append(r"[\s_-]*".join(tokens))
    if not patterns:
        return re.compile(r"(?!)")
    return re.compile(r"(?i)(?<![a-z0-9])(?:" + "|".join(patterns) + r")(?!\d|\.\d|[\s_-]*flash\b)")


def mentions_model(text, matcher):
    if not isinstance(text, str):
        return False
    marker = PROMPT_HEADER.search(text)
    return bool(matcher.search(text[:marker.start()] if marker else text))


def request_bytes(url, limit=10_000_000, retries=3):
    request = Request(url, headers={"User-Agent": "awesome-seedance-2-6-prompts/1.0"})
    for attempt in range(retries):
        try:
            with urlopen(request, timeout=25) as response:
                return response.read(limit)
        except HTTPError as error:
            if 400 <= error.code < 500 or attempt == retries - 1:
                raise
            time.sleep(0.5 * (attempt + 1))
        except OSError:
            if attempt == retries - 1:
                raise
            time.sleep(0.5 * (attempt + 1))


def read_json(url):
    return json.loads(request_bytes(url))


def read_text(url):
    return request_bytes(url).decode("utf-8", errors="ignore")


def post_address(url):
    parts = urlsplit(url)
    match = POST_PATH.fullmatch(parts.path)
    if parts.scheme == "https" and parts.hostname in {"x.com", "twitter.com", "www.x.com", "www.twitter.com"} and match:
        return match.groups()
    return None


def media_path(url):
    return urlsplit(url).path.rsplit(".", 1)[0]


def full_prompt(text):
    return text.strip() if isinstance(text, str) and len(text.strip()) >= 80 else ""


def prompt_has_web_link(text):
    return bool(isinstance(text, str) and WEB_LINK.search(text))


def prompt_promotes_product(text):
    return bool(isinstance(text, str) and PRODUCT_PROMO.search(text))


def prompt_from_caption(text):
    if not isinstance(text, str):
        return ""
    fenced = PROMPT_BLOCK.search(text)
    if fenced:
        return full_prompt(fenced.group(1))
    marker = PROMPT_HEADER.search(text)
    if not marker:
        return ""
    extracted = re.sub(r"(?:\s+https://t\.co/\S+)+\s*$", "", text[marker.end():]).strip()
    extracted = LEADING_POINTER.sub("", extracted).strip()
    for open_q, close_q in (('"', '"'), ("“", "”")):
        if extracted.startswith(open_q):
            end_q = extracted.rfind(close_q)
            if end_q > 80:
                extracted = extracted[1:end_q].strip()
                break
    return full_prompt(extracted)


def read_community_index(text):
    for line in text.splitlines():
        row = json.loads(line)
        if row.get("modelTag") != "Seedance 2.6" or row.get("sourceDateUtc", "") < LAUNCH_DATE:
            continue
        source = row.get("source") or {}
        if source.get("kind") != "x":
            continue
        url = source.get("url") or ""
        if url not in row.get("promptSourceUrls", []):
            continue
        yield Candidate(
            url, (source.get("name") or "").removeprefix("@"),
            row.get("title") or "", row.get("categoryId") or "", from_post_text=True,
        )


SOURCES = (
    ("https://huggingface.co/datasets/karmen-beatapi/seedance-2-6-prompts/resolve/main/prompts.jsonl",
     read_community_index, "text"),
)


def prompt_hash(prompt):
    normalized = " ".join(prompt.split())
    return "sha256:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def exclusion_keys(entry):
    # Freebeat showcase IDs are reused by different model galleries.
    if not entry["id"].startswith("fb-"):
        yield entry["id"]
    if entry.get("prompt"):
        yield prompt_hash(entry["prompt"])


def load_excluded_ids(cache_path, sister_urls=SISTER_PROMPTS_URLS):
    excluded = set(read_local(cache_path, []))
    for url in sister_urls:
        try:
            for item in read_json(url):
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    excluded.update(exclusion_keys(item))
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"Sister exclusion list unavailable ({url}): {error}", flush=True)
    return excluded


def discover(sources):
    candidates = []
    loaded = 0
    for item in sources:
        url, read = item[0], item[1]
        kind = item[2] if len(item) > 2 else "json"
        try:
            payload = read_text(url) if kind == "text" else read_json(url)
            if kind == "json" and not isinstance(payload, (list, dict)):
                raise ValueError("expected a JSON list or object")
            found = list(read(payload))
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"Source skipped {url}: {error}", flush=True)
            continue
        loaded += 1
        candidates.extend(found)
        if kind == "text":
            size = len(payload.splitlines())
        elif isinstance(payload, dict):
            size = len(payload.get("cards") or payload.get("cases") or payload)
        else:
            size = len(payload)
        print(f"Source loaded {url}: {size} rows, {len(found)} candidates", flush=True)
    return loaded, candidates


def group_posts(candidates):
    posts = defaultdict(list)
    invalid = 0
    for candidate in candidates:
        address = post_address(candidate.post_url)
        if not address:
            invalid += 1
            continue
        handle, post_id = address
        if candidate.creator and handle.lower() != "i" and handle.lower() != candidate.creator.lower():
            invalid += 1
            continue
        posts[post_id].append(candidate)
    return posts, invalid


def verify_post(post_id):
    try:
        result = read_json(FX + post_id)
    except HTTPError as error:
        if error.code in {404, 410}:
            return {"status": "missing post"}
        raise
    if result.get("code") in {404, 410}:
        return {"status": "missing post"}
    tweet = result["tweet"]
    if str(tweet["id"]) != post_id:
        raise ValueError(f"FxTwitter returned a different post for {post_id}")
    videos = []
    for video in (tweet.get("media") or {}).get("videos", []):
        thumbnail = urlsplit(video.get("thumbnail_url") or "")
        url = urlsplit(video.get("url") or "")
        if (thumbnail.scheme, thumbnail.hostname, url.scheme, url.hostname) != (
            "https", "pbs.twimg.com", "https", "video.twimg.com",
        ) or video.get("type") != "video":
            continue
        videos.append({
            "thumbnail": video["thumbnail_url"], "url": video["url"],
            "duration": video.get("duration"), "width": video.get("width"), "height": video.get("height"),
        })
    text = tweet.get("text") or ""
    published = datetime.fromtimestamp(tweet["created_timestamp"], timezone.utc).date().isoformat()
    return {
        "status": "found", "creator": tweet["author"]["screen_name"], "published": published,
        "text": text,
        "videos": videos, "language": tweet.get("lang") or "und",
        "prompt": prompt_from_caption(text),
        "likes": tweet.get("likes") or 0,
    }


def download_preview(thumbnail):
    parts = urlsplit(thumbnail)
    path = media_path(thumbnail)
    for size in ("small", "360x360", "240x240"):
        url = urlunsplit((parts.scheme, parts.netloc, path, urlencode({"format": "jpg", "name": size}), ""))
        try:
            image = request_bytes(url, MAX_PREVIEW_BYTES)
        except HTTPError as error:
            if error.code != 404:
                raise
            continue
        if len(image) < MAX_PREVIEW_BYTES and image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9"):
            return image
    return None


def prompt_language(prompt, declared, post_language):
    if declared:
        return LANGUAGES.get(declared.lower(), declared)
    east_asian = EAST_ASIAN.findall(prompt)
    if len(east_asian) >= sum(c.isascii() and c.isalpha() for c in prompt) / 3 and east_asian:
        return "ja" if re.search(r"[\u3040-\u30ff]", prompt) else "zh-CN"
    normalized = LANGUAGES.get(post_language.lower(), post_language)
    return normalized if normalized not in {"zh-CN", "ja", "und", "qme", "zxx"} else "en"


def video_ratio(video):
    width, height = video["width"], video["height"]
    if width and height:
        nearest = min(RATIOS, key=lambda ratio: abs(width / height - ratio[0] / ratio[1]))
        if abs(width / height - nearest[0] / nearest[1]) < 0.07:
            return RATIOS[nearest]
    return None


def prompt_mode(candidates, prompt):
    declared = next((MODES[entry.mode] for entry in candidates if entry.mode in MODES), "")
    if declared == "edit" or EDIT_RE.search(prompt):
        return "edit"
    if IMAGE_START.search(prompt) and not OTHER_REFERENCE.search(prompt):
        return "i2v"
    if declared in {"i2v", "reference"}:
        return declared
    if not REFS.search(prompt):
        return "t2v"
    return "reference"


def prompt_category(candidates):
    mapped = [
        CATEGORY_BY_SOURCE[key]
        for entry in candidates
        if (key := re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", entry.category.lower())) in CATEGORY_BY_SOURCE
    ]
    for preferred in ("music-videos", "ads-fashion", "dialogue-comedy", "animation"):
        if preferred in mapped:
            return preferred
    return mapped[0] if mapped else "more"


def choose_entry(post_id, candidates, verified, titles, added, model_matcher=None):
    matcher = model_matcher or compile_model_matcher()
    entry_id = f"x-{post_id}"
    if verified["status"] != "found":
        return verified["status"], None
    if verified["published"] < LAUNCH_DATE:
        return "before Seedance 2.6 launch", None
    creator = verified["creator"]
    if creator.lower() in RIVAL_CREATORS:
        return "rival platform account", None
    matched = [entry for entry in candidates if not entry.creator or entry.creator.lower() == creator.lower()]
    if not matched:
        return "author mismatch", None
    if not mentions_model(verified.get("text") or "", matcher):
        return "not Seedance 2.6", None
    videos = verified["videos"]
    if not videos:
        return "no creator video and thumbnail", None
    selected = next((entry for entry in matched if entry.prompt), None)
    verified_prompt = verified.get("prompt") or prompt_from_caption(verified.get("text") or "")
    if all(entry.from_post_text for entry in matched):
        prompt = verified_prompt
    elif verified_prompt and (not selected or len(verified_prompt) >= len(selected.prompt)):
        prompt = verified_prompt
    else:
        prompt = selected.prompt if selected else ""
    if not prompt or re.search(r"(?im)^\s*(?:prompt[^\n]{0,40}(?:excerpt|abridged|shortened)|プロンプト（短縮版）)", verified.get("text") or ""):
        return "no full prompt", None
    if any(prompt_has_web_link(text) for text in (verified_prompt, *(entry.prompt for entry in matched))):
        return "prompt contains web link", None
    if prompt_promotes_product(prompt):
        return "prompt promotes another product", None
    title = titles.get(post_id) or next(
        (entry.title for entry in matched if entry.title and not EAST_ASIAN.search(entry.title)), ""
    )
    if not title:
        return "no English title", None
    if selected and selected.media_hint:
        video = next((v for v in videos if media_path(v["thumbnail"]) == media_path(selected.media_hint)), None)
        if video is None:
            return "prompt and creator video differ", None
    elif len(videos) == 1:
        video = videos[0]
    else:
        return "ambiguous creator video", None

    return "ready", {
        "id": entry_id, "title": title, "category": prompt_category(matched),
        "mode": prompt_mode(matched, prompt),
        "duration": video["duration"], "aspect_ratio": video_ratio(video),
        "language": prompt_language(prompt, selected.language if selected else "", verified["language"]),
        "prompt": prompt, "creator": creator, "post_url": f"https://x.com/{creator}/status/{post_id}",
        "thumbnail": video["thumbnail"], "video_url": video["url"], "date_added": added,
        "likes": verified["likes"],
    }


def compact_jpeg_bytes(source_path):
    raw = source_path.read_bytes()
    if len(raw) < MAX_PREVIEW_BYTES and raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9"):
        return raw
    for scale, quality in (("600", "5"), ("540", "7"), ("480", "9")):
        with NamedTemporaryFile(suffix=".jpg", delete=False) as staged:
            temp = Path(staged.name)
        try:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error", "-i", str(source_path),
                    "-frames:v", "1", "-vf", f"scale='min({scale},iw)':-2", "-q:v", quality, str(temp),
                ],
                check=True, timeout=20,
            )
            data = temp.read_bytes()
            if len(data) < MAX_PREVIEW_BYTES and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
                return data
        finally:
            temp.unlink(missing_ok=True)
    return raw


def parse_freebeat_result_table(result_md_text):
    rows = {}
    for line in result_md_text.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|", 8)]
        if len(cells) < 9:
            continue
        film_key = cells[0].strip("`")
        if film_key not in FREEBEAT_FILMS:
            continue
        duration = re.search(r"(\d+(?:\.\d+)?)\s*s", cells[1])
        resolution = re.search(r"\b\d+p\b", cells[3])
        serial = re.search(r"/\s*`([^`]+)`", cells[5])
        prompt = full_prompt(cells[8])
        if duration and resolution and serial and prompt:
            rows[film_key] = {
                "duration": float(duration.group(1)),
                "aspect_ratio": cells[2].strip("`"),
                "prompt": prompt,
                "resolution": resolution.group(),
                "serialNo": serial.group(1),
            }
    return rows


def ingest_freebeat_films(entries, verification, root=ROOT, films_dir=DEFAULT_FREEBEAT_FILMS_DIR, added=None):
    films_path = Path(films_dir)
    result_md = films_path / "RESULT.md"
    web_dir = films_path / "web"
    if not result_md.exists() or not web_dir.is_dir():
        return entries, 0

    parsed = parse_freebeat_result_table(result_md.read_text(encoding="utf-8"))
    if not parsed:
        return entries, 0

    if __package__:
        from .build_readme import PAGE_URL
    else:
        from build_readme import PAGE_URL

    added = added or datetime.now(timezone.utc).date().isoformat()
    by_id = {entry["id"]: index for index, entry in enumerate(entries)}
    updated = list(entries)
    ingested = 0
    for film_key, (title, category) in FREEBEAT_FILMS.items():
        row = parsed.get(film_key)
        poster = web_dir / f"{film_key}.jpg"
        if not row or not poster.exists():
            continue
        fb_id = f"fb-{film_key}"
        preview_bytes = compact_jpeg_bytes(poster)
        write_if_changed(root / "previews" / f"{fb_id}.jpg", preview_bytes)
        entry = {
            "id": fb_id,
            "title": title,
            "category": category,
            "mode": "t2v",
            "duration": int(row["duration"]) if float(row["duration"]).is_integer() else row["duration"],
            "aspect_ratio": row["aspect_ratio"],
            "language": "en",
            "prompt": row["prompt"],
            "creator": "Freebeat",
            "post_url": PAGE_URL,
            "thumbnail": f"previews/{fb_id}.jpg",
            "video_url": f"{FREEBEAT_VIDEO_BASE}/{film_key}.mp4",
            "date_added": added,
            "likes": 0,
        }
        if fb_id in by_id:
            entry["date_added"] = updated[by_id[fb_id]].get("date_added", added)
            updated[by_id[fb_id]] = entry
        else:
            updated.append(entry)
            by_id[fb_id] = len(updated) - 1
            ingested += 1
        verification[fb_id] = {
            "status": "found",
            "model": "Seedance 2.6",
            "model_id": 274,
            "source": "Freebeat staging",
            "source_date": entry["date_added"],
            "evidence": "Benchmark RESULT.md pairs the final prompt with the completed generation task.",
            "serialNo": row["serialNo"],
            "resolution": row["resolution"],
            "prompt_hash": prompt_hash(entry["prompt"]),
            "video_url": entry["video_url"],
            "preview": {
                "kind": "output video frame",
                "source": entry["thumbnail"],
                "bytes": len(preview_bytes),
            },
            "duration": entry["duration"],
            "aspect_ratio": entry["aspect_ratio"],
        }
    return updated, ingested


def read_local(path, empty):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else empty


def write_if_changed(path, content):
    if path.exists() and path.read_bytes() == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        temp = Path(staged.name)
        try:
            staged.write(content)
            staged.close()
            temp.chmod(0o644)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def sync(root=ROOT, sources=None, model_terms=DEFAULT_MODEL_TERMS, films_dir=DEFAULT_FREEBEAT_FILMS_DIR, sister_urls=SISTER_PROMPTS_URLS):
    loaded, candidates = discover(SOURCES if sources is None else sources)
    if not loaded:
        print("No source loaded. No files changed.")
        return 1

    data = root / "data"
    existing = read_local(data / "prompts.json", [])
    verification = read_local(data / "verification.json", {})
    titles = read_local(data / "english-titles.json", {})
    excluded_ids = load_excluded_ids(data / "excluded-ids.json", sister_urls=sister_urls)
    model_matcher = compile_model_matcher(model_terms)
    published = {
        address[1]
        for entry in existing
        if (address := post_address(entry["post_url"])) is not None
    }
    posts, invalid = group_posts(candidates)
    duplicates = len(candidates) - invalid - len(posts)
    results = Counter()
    if invalid:
        results["invalid X URL or creator"] = invalid
    pending = {}
    for post_id, group in sorted(posts.items()):
        if f"x-{post_id}" in excluded_ids:
            results["in sister repo"] += 1
        elif post_id in published:
            results["already published"] += 1
        elif not any(entry.prompt or entry.from_post_text for entry in group):
            results["no full prompt"] += 1
        else:
            pending[post_id] = group

    unchecked = [post_id for post_id in pending if post_id not in verification]
    added = datetime.now(timezone.utc).date().isoformat()
    new_entries = []
    new_previews = {}
    seen_prompts = {prompt_hash(entry["prompt"]) for entry in existing}
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for post_id, result in zip(unchecked, pool.map(verify_post, unchecked)):
                verification[post_id] = result
            ready = {}
            for post_id, group in pending.items():
                status, entry = choose_entry(
                    post_id, group, verification[post_id], titles, added,
                    model_matcher=model_matcher,
                )
                if entry is None:
                    results[status] += 1
                elif not excluded_ids.isdisjoint(exclusion_keys(entry)):
                    results["in sister repo"] += 1
                else:
                    ready[post_id] = entry
            thumbs = (entry["thumbnail"] for entry in ready.values())
            for entry, preview in zip(ready.values(), pool.map(download_preview, thumbs)):
                digest = prompt_hash(entry["prompt"])
                if digest in seen_prompts:
                    results["duplicate prompt"] += 1
                elif preview:
                    seen_prompts.add(digest)
                    new_entries.append(entry)
                    new_previews[entry["id"]] = preview
                else:
                    results["no thumbnail under 200 KB"] += 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Verification stopped: {error}. No files changed.", flush=True)
        return 1

    entries = existing + new_entries
    entries, fb_ingested = ingest_freebeat_films(entries, verification, root=root, films_dir=films_dir, added=added)
    for entry in entries:
        if not excluded_ids.isdisjoint(exclusion_keys(entry)):
            raise ValueError(f"Sister repo prompt reused: {entry['id']}")
        if not ID_RE.fullmatch(entry["id"]):
            raise ValueError(f"Invalid prompt id: {entry['id']}")
        write_if_changed(data / "prompts" / f"{entry['id']}.txt", entry["prompt"].encode("utf-8"))
    for entry_id, preview in new_previews.items():
        write_if_changed(root / "previews" / f"{entry_id}.jpg", preview)
    if excluded_ids:
        write_if_changed(data / "excluded-ids.json", json_bytes(sorted(excluded_ids)))
    write_if_changed(data / "verification.json", json_bytes(verification))
    write_if_changed(data / "prompts.json", json_bytes(entries))

    print(f"{len(candidates)} candidates; {len(posts)} unique X posts; {duplicates} duplicates")
    print(f"FxTwitter checks: {len(unchecked)} new, {len(pending) - len(unchecked)} cached")
    post_cache = [result for key, result in verification.items() if key.isdigit()]
    print(f"X posts verified: {sum(result.get('status') == 'found' for result in post_cache)} found, "
          f"{sum(result.get('status') == 'missing post' for result in verification.values())} missing in cache")
    print(f"Freebeat films ingested: {fb_ingested}")
    print(f"Published: {len(new_entries) + fb_ingested} new, {len(entries)} total, "
          f"{len({entry['creator'].lower() for entry in entries})} creators")
    for reason, count in sorted(results.items()):
        print(f"{reason}: {count}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Sync verified Seedance 2.6 prompts.")
    parser.add_argument("--terms", nargs="+", default=list(DEFAULT_MODEL_TERMS), help="Model search terms required in verified posts.")
    parser.add_argument("--films-dir", default=str(DEFAULT_FREEBEAT_FILMS_DIR), help="Optional directory containing Freebeat films and RESULT.md.")
    args = parser.parse_args()
    return sync(model_terms=tuple(args.terms), films_dir=Path(args.films_dir))


if __name__ == "__main__":
    raise SystemExit(main())
