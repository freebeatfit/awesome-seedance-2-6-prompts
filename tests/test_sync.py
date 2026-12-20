import contextlib
import io
import json
import re
import unittest
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts import build_readme, sync

PROMPT = "Create a 10-second wide shot of a singer walking into a pool of blue stage light as the first chorus begins."
THUMBNAIL = "https://pbs.twimg.com/ext_tw_video_thumb/42/img/preview.jpg"
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def candidate(post_id="42", title="Singer in Blue Light"):
    return sync.Candidate(f"https://x.com/Singer/status/{post_id}", "Singer", title, "music-video", PROMPT)


def source_rows(rows):
    return rows


def verified(creator="Singer", text="Made with Seedance 2.6\n\nPrompt 👇\n" + PROMPT, prompt=PROMPT):
    return {
        "status": "found", "creator": creator, "published": "2026-12-18", "language": "en", "text": text, "prompt": prompt, "likes": 19,
        "videos": [{"thumbnail": THUMBNAIL, "url": "https://video.twimg.com/clip.mp4",
                    "width": 1280, "height": 720, "duration": 10}],
    }


class SyncTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))

    def run_sync(self, *sources, films_dir=None, sister_url=None):
        missing_films = films_dir or (self.root / "no-films")
        return sync.sync(
            self.root,
            [(url, source_rows) for url in sources],
            films_dir=missing_films,
            sister_urls=(sister_url,) if sister_url else (),
        )

    def entries(self):
        return json.loads((self.root / "data/prompts.json").read_bytes())

    @patch.object(sync, "download_preview", return_value=b"preview")
    @patch.object(sync, "verify_post", return_value=verified())
    @patch.object(sync, "read_json")
    def test_dedupes_post_ids_and_skips_failed_source(self, read, verify, download):
        read.side_effect = [OSError("unavailable"), [candidate(), candidate(title="Alternate title")]]
        self.assertEqual(self.run_sync("unavailable-url", "working-url"), 0)
        verify.assert_called_once_with("42")
        download.assert_called_once_with(THUMBNAIL)
        self.assertEqual([entry["id"] for entry in self.entries()], ["x-42"])
        self.assertEqual((self.root / "data/prompts/x-42.txt").read_text(), PROMPT)
        self.assertIn("Source skipped unavailable-url", self.output.getvalue())

    @patch.object(sync, "download_preview", return_value=b"preview")
    @patch.object(sync, "verify_post", return_value=verified())
    @patch.object(sync, "read_json")
    def test_published_ids_and_curated_entries_survive_refresh(self, read, verify, download):
        read.return_value = [candidate()]
        self.assertEqual(self.run_sync("working-url"), 0)
        path = self.root / "data/prompts.json"
        curated = self.entries() + [{
            "id": "fal-test-clip", "title": "Official Test Clip", "category": "short-films",
            "mode": "t2v", "duration": 10.0, "aspect_ratio": "16:9", "language": "en",
            "prompt": PROMPT, "creator": "fal", "post_url": "https://fal.ai/learn/tools/how-to-use-seedance-2-6",
            "thumbnail": "previews/fal-test-clip.jpg", "video_url": "https://example.com/clip.mp4",
            "date_added": "2026-12-10", "likes": 0,
        }]
        path.write_text(json.dumps(curated, indent=2) + "\n")
        original = path.read_bytes(), path.stat().st_mtime_ns
        read.return_value = [candidate(title="Renamed upstream")]
        self.assertEqual(self.run_sync("working-url"), 0)
        read.return_value = []
        self.assertEqual(self.run_sync("working-url"), 0)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), original)
        self.assertTrue((self.root / "data/prompts/fal-test-clip.txt").exists())
        verify.assert_called_once_with("42")
        download.assert_called_once_with(THUMBNAIL)

    @patch.object(sync, "read_json", side_effect=OSError("unavailable"))
    def test_all_sources_failing_keeps_files_untouched(self, read):
        path = self.root / "data/prompts.json"
        path.parent.mkdir()
        path.write_text("[]\n")
        original = path.read_bytes(), path.stat().st_mtime_ns
        self.assertEqual(self.run_sync("unavailable-url"), 1)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), original)
        self.assertFalse((path.parent / "verification.json").exists())

    @patch.object(sync, "download_preview")
    @patch.object(sync, "verify_post", return_value=verified("SomebodyElse"))
    @patch.object(sync, "read_json", return_value=[candidate()])
    def test_wrong_author_is_not_published_and_is_cached(self, read, verify, download):
        self.assertEqual(self.run_sync("working-url"), 0)
        self.assertEqual(self.run_sync("working-url"), 0)
        self.assertEqual(self.entries(), [])
        verify.assert_called_once_with("42")
        download.assert_not_called()
        self.assertIn("author mismatch: 1", self.output.getvalue())

    @patch.object(sync, "download_preview")
    @patch.object(sync, "verify_post", return_value=verified(text="Made with Seedance 2.5 standard"))
    @patch.object(sync, "read_json", return_value=[candidate()])
    def test_other_model_post_is_rejected(self, read, verify, download):
        self.assertEqual(self.run_sync("working-url"), 0)
        self.assertEqual(self.entries(), [])
        download.assert_not_called()
        self.assertIn("not Seedance 2.6: 1", self.output.getvalue())

    @patch.object(sync, "download_preview")
    @patch.object(sync, "verify_post", return_value=verified())
    @patch.object(sync, "read_json")
    def test_sister_repo_ids_are_excluded(self, read, verify, download):
        read.side_effect = [[candidate(post_id="42")], [{"id": "x-42"}]]
        self.assertEqual(self.run_sync("working-url", sister_url="sister-url"), 0)
        self.assertEqual(self.entries(), [])
        verify.assert_not_called()
        download.assert_not_called()
        self.assertIn("in sister repo: 1", self.output.getvalue())

    @patch.object(sync, "download_preview")
    @patch.object(sync, "verify_post", return_value=verified())
    @patch.object(sync, "read_json")
    def test_both_sister_repos_exclude_ids_and_prompt_hashes(self, read, verify, download):
        read.side_effect = [
            [candidate(post_id="42"), candidate(post_id="43")],
            [{"id": "x-42"}],
            [{"id": "other-provider-id", "prompt": PROMPT.replace("stage light", "stage\nlight")}],
        ]
        self.assertEqual(sync.sync(
            self.root, [("working-url", source_rows)], films_dir=self.root / "no-films",
            sister_urls=("seedance-2", "seedance-2-5-flash"),
        ), 0)
        verify.assert_called_once_with("43")
        download.assert_not_called()
        self.assertEqual(self.entries(), [])
        self.assertIn("in sister repo: 2", self.output.getvalue())

    def test_community_index_requires_launch_date_model_and_original_post(self):
        row = {
            "source": {"kind": "x", "url": "https://x.com/Singer/status/42", "name": "@Singer"},
            "modelTag": "Seedance 2.6", "sourceDateUtc": "2026-12-18", "title": "Singer in Blue Light",
            "promptSourceUrls": ["https://x.com/Singer/status/42"], "prompt": "Aggregator text",
        }
        payload = "\n".join(json.dumps(item) for item in (
            row, dict(row, modelTag="Seedance 2.6 Flash"), dict(row, sourceDateUtc="2026-12-17"),
            dict(row, promptSourceUrls=[]),
        ))
        results = list(sync.read_community_index(payload))
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].from_post_text)
        self.assertEqual(results[0].prompt, "")

    def test_model_term_matcher_covers_variants_and_rejects_standard(self):
        matcher = sync.compile_model_matcher()
        for good in (
            "Made with Seedance 2.6 720p",
            "Testing Seedance2.6 on 480p",
            "Generated on SD 2.6 today",
            "model: seedance-2.6",
            "Seedance 2.6 test clip",
            "This was made with Seedance 2.6.",
        ):
            self.assertTrue(sync.mentions_model(good, matcher), good)
        for bad in (
            "Made with Seedance 2.5 at 1080p",
            "Seedance 2.0 test clip",
            "Gemini 2.5 Flash comparison",
            "Made with Seedance 2.6 Flash",
            "Made with Seedance 2.60",
            "Made with Seedance 2.5\nPrompt: Think of Seedance 2.6 as a reference.",
        ):
            self.assertFalse(sync.mentions_model(bad, matcher), bad)

    def test_rival_creator_and_promo_prompt_are_rejected(self):
        rival = sync.Candidate("https://x.com/runwayml/status/99", "runwayml", "Launch clip", "action", PROMPT)
        self.assertEqual(
            sync.choose_entry("99", [rival], verified(creator="runwayml"), {}, "2026-12-10"),
            ("rival platform account", None),
        )
        no_caption_prompt = verified(text="Made with Seedance 2.6", prompt="")
        www_candidate = sync.Candidate(
            "https://x.com/Singer/status/43", "Singer", "Singer in Blue Light", "music-video",
            PROMPT + " Visit www.example.com for more.",
        )
        self.assertEqual(
            sync.choose_entry("43", [www_candidate], no_caption_prompt, {}, "2026-12-10"),
            ("prompt contains web link", None),
        )
        promo_candidate = sync.Candidate(
            "https://x.com/Singer/status/44", "Singer", "Singer in Blue Light", "music-video",
            "Connect Higgsfield MCP and generate a 10-second music video with dramatic concert lighting and crowd cheers.",
        )
        self.assertEqual(
            sync.choose_entry("44", [promo_candidate], no_caption_prompt, {}, "2026-12-10"),
            ("prompt promotes another product", None),
        )
        clean_candidate = sync.Candidate(
            "https://x.com/Singer/status/45", "Singer", "Singer in Blue Light", "music-video",
            PROMPT + " Rendered in Three.js using stage.png.",
        )
        status, entry = sync.choose_entry("45", [clean_candidate], no_caption_prompt, {}, "2026-12-10")
        self.assertEqual(status, "ready")
        self.assertEqual(entry["id"], "x-45")

    def test_caption_prompt_extraction_supports_standard_and_fenced_formats(self):
        marketing = "Generate up to 30 seconds at 720p with native sound. Here is my first creation on Flash."
        self.assertEqual(sync.prompt_from_caption(marketing), "")
        self.assertEqual(sync.prompt_from_caption("Prompt 👇\n\n" + PROMPT + "\nhttps://t.co/clip"), PROMPT)
        quoted = f'Here is the prompt:\n"{PROMPT}"\n\nPretty wild right?'
        self.assertEqual(sync.prompt_from_caption(quoted), PROMPT)
        fenced = f"Intro text\n===プロンプト開始===\n{PROMPT}\n===プロンプト終了===\nOutro"
        self.assertEqual(sync.prompt_from_caption(fenced), PROMPT)
        compact = f"Video: Seedance 2.6 720p\nPrompt:{PROMPT}"
        self.assertEqual(sync.prompt_from_caption(compact), PROMPT)

    def test_edit_and_reference_modes_are_detected(self):
        edit_prompt = "In @Video1, change the jacket and its pouch to the mustard yellow colourway shown in @Image1 while leaving the camera path untouched."
        self.assertEqual(sync.prompt_mode([], edit_prompt), "edit")
        extend_prompt = "Continue @Video1 from its final moment as the balloon climbs higher above the rock chimneys into early morning sunlight."
        self.assertEqual(sync.prompt_mode([], extend_prompt), "edit")
        ref_prompt = "A 10-second animated short starring the boy from @Image1 walking through a grey clay city and painting it in colour."
        self.assertEqual(sync.prompt_mode([], ref_prompt), "reference")
        self.assertEqual(sync.prompt_mode([], PROMPT), "t2v")

    @patch.object(sync, "read_json")
    def test_freebeat_film_ingestion_runs_when_present_and_skips_when_absent(self, read):
        entries, count = sync.ingest_freebeat_films([], {}, root=self.root, films_dir=self.root / "missing")
        self.assertEqual((entries, count), ([], 0))

        films_dir = self.root / "films"
        (films_dir / "web").mkdir(parents=True)
        (films_dir / "web" / "dialogue.jpg").write_bytes(JPEG_BYTES)
        (films_dir / "RESULT.md").write_text(
            "| ID | Duration | Ratio | Resolution | Credits | Task | Verdict | Wall | Final Prompt |\n"
            "|---|---|---|---|---|---|---|---|---|\n"
            f"| `dialogue` | 8 s / `8.064 s` | 16:9 | `1280×720` (`720p`) | `504` | id `1` / `D123` | keep | `130 s` | {PROMPT} |\n",
            encoding="utf-8",
        )
        excluded = self.root / "data/excluded-ids.json"
        excluded.parent.mkdir()
        excluded.write_text('["fb-dialogue"]\n')
        read.side_effect = [[], [{"id": "fb-dialogue", "prompt": "A different film from the sister gallery."}]]
        self.assertEqual(self.run_sync("working-url", films_dir=films_dir, sister_url="sister-url"), 0)
        self.assertIn("Freebeat films ingested: 1", self.output.getvalue())
        entries = self.entries()
        self.assertEqual(entries[0]["id"], "fb-dialogue")
        self.assertEqual(entries[0]["creator"], "Freebeat")
        self.assertEqual(entries[0]["category"], "dialogue-comedy")
        self.assertEqual(entries[0]["duration"], 8)
        self.assertEqual(entries[0]["aspect_ratio"], "16:9")
        self.assertEqual((self.root / "previews/fb-dialogue.jpg").read_bytes(), JPEG_BYTES)
        self.assertEqual((self.root / "data/prompts/fb-dialogue.txt").read_text(), PROMPT)
        verification = json.loads((self.root / "data/verification.json").read_bytes())["fb-dialogue"]
        self.assertEqual(verification["model_id"], 274)
        self.assertEqual(verification["serialNo"], "D123")
        self.assertEqual(verification["resolution"], "720p")
        pages = build_readme.render_all(entries)
        self.assertIn("?prompt_id=fb-dialogue&", pages[Path("README.md")])

    def test_every_readme_links_each_entry_with_prompt_id_and_both_sister_repos(self):
        _, entry = sync.choose_entry("42", [candidate()], verified(), {}, "2026-12-10")
        for path, readme in build_readme.render_all([entry]).items():
            if not path.name.startswith("README"):
                continue
            with self.subTest(path=path):
                urls = re.findall(re.escape(build_readme.PAGE_URL) + r"[^\s\"\)]+", readme)
                queries = [parse_qs(urlsplit(unescape(url)).query) for url in urls]
                self.assertEqual(sum(q.get("prompt_id") == ["x-42"] for q in queries), 3)
                self.assertTrue(all(q.get("utm_source") == ["github"] for q in queries))
                self.assertTrue(all(q.get("utm_medium") == ["awesome_repo"] for q in queries))
                self.assertTrue(all(q.get("utm_campaign") == ["seedance26"] for q in queries))
                self.assertIn("https://github.com/freebeatfit/awesome-seedance-2-prompts", readme)
                self.assertIn("https://github.com/freebeatfit/awesome-seedance-2-5-flash-prompts", readme)

    def test_long_readmes_link_to_full_prompt(self):
        _, entry = sync.choose_entry("42", [candidate()], verified(), {}, "2026-12-10")
        entry["prompt"] = PROMPT * 7000
        pages = build_readme.render_all([entry])
        self.assertIn("(prompts/music-videos.md#x-42)", pages[Path("README.md")])
        self.assertIn(entry["prompt"], pages[Path("prompts/music-videos.md")])
        for path, readme in pages.items():
            if path.name.startswith("README"):
                self.assertLess(len(readme.encode()), build_readme.README_LIMIT)

    def test_categories_come_only_from_source_mapping_or_more(self):
        unmapped = sync.Candidate(
            "https://x.com/Singer/status/42", "Singer", "Music video action battle", "brand-new-source-cat",
            "Create a music video dance performance with comedy dialogue and anime action chase scenes.",
        )
        self.assertEqual(sync.prompt_category([unmapped]), "more")
        commercial = sync.Candidate(
            "https://x.com/Singer/status/43", "Singer", "Music video", "product-commercials",
            "Create a music video dance performance with neon lights and crowd applause.",
        )
        self.assertEqual(sync.prompt_category([commercial]), "ads-fashion")
        _, entry = sync.choose_entry("42", [unmapped], verified(), {}, "2026-12-10")
        self.assertEqual(entry["category"], "more")
        pages = build_readme.render_all([entry])
        self.assertIn("- [More](#more) (1)", pages[Path("README.md")])
        self.assertIn("## More\n", pages[Path("README.md")])
        self.assertIn("- [更多](#more) (1)", pages[Path("README.zh-CN.md")])

    def test_chinese_language_normalizes_to_zh_cn(self):
        zh_prompt = "制作一支15秒电影质感短片，镜头缓慢推进，雨夜霓虹反射在积水路面上，人物回眸微笑。"
        self.assertEqual(sync.prompt_language(zh_prompt, "", "zh"), "zh-CN")
        self.assertEqual(sync.prompt_language(PROMPT, "zh", "zh"), "zh-CN")
        self.assertEqual(sync.prompt_language(PROMPT, "zh-CN", "zh"), "zh-CN")
        self.assertEqual(sync.prompt_language(PROMPT, "", "zh"), "en")

    def test_comparison_table_renders_five_rows_in_all_languages(self):
        _, entry = sync.choose_entry("42", [candidate()], verified(), {}, "2026-12-10")
        pages = build_readme.render_all([entry])
        en = pages[Path("README.md")]
        for expected in (
            "| **Prompt** | Copy, paste, adjust | Already filled in, press create |",
            "| **References** | Find a tool that takes them | Text, image, video and audio |",
            "| **Frame** | Set it yourself | 21:9 · 16:9 · 4:3 · 1:1 · 3:4 · 9:16 in one tap |",
            "| **Music video** | Edit it yourself | Turn any song into one |",
            "| **Start** | New account at every tool | Up to **1,300 free credits** |",
        ):
            self.assertIn(expected, en)
        for lang, labels in build_readme.LABELS.items():
            page = pages[build_readme.readme_path(lang)]
            self.assertEqual(len(labels.rows), 5)
            for aspect, copy, click in labels.rows:
                self.assertIn(f"| **{aspect}** | {copy} | {click} |", page)

    def test_platform_credits_and_sources_render_as_plain_text_while_x_creators_keep_links(self):
        _, x_entry = sync.choose_entry("42", [candidate()], verified(), {}, "2026-12-10")
        platform_entry = {
            "id": "fal-test-clip", "title": "Official Test Clip", "category": "short-films",
            "mode": "t2v", "duration": 8, "aspect_ratio": "16:9", "language": "en",
            "prompt": PROMPT, "creator": "fal", "post_url": "https://fal.ai/learn/tools/how-to-use-seedance-2-6",
            "thumbnail": "previews/fal-test-clip.jpg", "video_url": "https://example.com/clip.mp4",
            "date_added": "2026-12-10", "likes": 0,
        }
        pages = build_readme.render_all([x_entry, platform_entry])
        readme = pages[Path("README.md")]
        category_page = pages[Path("prompts/short-films.md")]
        self.assertIn("[@Singer](https://x.com/Singer/status/42) ·", readme)
        self.assertIn("\nfal · **[Try it on Freebeat →]", readme)
        self.assertIn("\nfal · **[Try it on Freebeat →]", category_page)
        self.assertEqual(build_readme.format_credit({
            "creator": "Higgsfield", "post_url": "https://x.com/higgsfield/status/99",
        }), "Higgsfield")
        self.assertNotIn("fal.ai", readme)
        self.assertNotIn("fal.ai", category_page)
        self.assertNotIn("siray.ai", readme)
        self.assertNotIn("char-gen.com", readme)
        self.assertNotIn("PoyoAPI", readme)
        self.assertNotIn("Evolink-AI", readme)
        self.assertIn("fal · Higgsfield · Flova · OpenRouter", readme)
        self.assertIn("with **native sound**", readme)
        self.assertNotIn("optional native sound", readme)
        self.assertNotIn("ready in about", readme)


if __name__ == "__main__":
    unittest.main()
