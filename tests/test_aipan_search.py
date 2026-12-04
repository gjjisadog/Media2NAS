import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


SCRIPT = Path(__file__).resolve().parents[1] / "aipan-search-skill/scripts/search.py"
spec = importlib.util.spec_from_file_location("aipan_search", SCRIPT)
search = importlib.util.module_from_spec(spec)
spec.loader.exec_module(search)


class SearchTests(unittest.TestCase):
    def setUp(self):
        mock = patch.object(search, "fetch_pansou", return_value=("pansou-direct", None, "模拟失败"))
        mock.start()
        self.addCleanup(mock.stop)
        mock = patch.object(search, "fetch_pansousuo", return_value=("pansousuo", None, "模拟失败"))
        mock.start()
        self.addCleanup(mock.stop)

    def test_request_uses_current_api_and_body(self):
        def respond(request, timeout):
            self.assertEqual(request.full_url, "https://search.aipan.me/api/sources/local")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(json.loads(request.data), {"name": "大闹天宫"})
            self.assertEqual(timeout, 25)
            return io.BytesIO(b'{"code":200,"list":[]}')

        with patch.object(search, "urlopen", side_effect=respond):
            self.assertEqual(search.fetch_source("local", "大闹天宫"), ("local", [], None))

    def test_filters_deduplicates_and_keeps_links_out_of_summary(self):
        url = "https://pan.baidu.com/s/example"
        items = [{"name": f"电影 4K {url} 提取码：1234", "links": [
            {"service": "BAIDU", "link": url, "pwd": "1234"},
            {"service": "QUARK", "link": "https://pan.quark.cn/s/example"},
            {"service": "BAIDU", "link": "https://pan.baidu.com.attacker.example/s/bad"},
        ]}]

        def fetch(source, keyword):
            if source == "local":
                return source, items, None
            if source == "pansou":
                return source, items[:1], None
            return source, None, "网络请求失败或超时"

        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, patch.object(search, "fetch_source", side_effect=fetch), patch.object(tempfile, "tempdir", directory), contextlib.redirect_stdout(stdout):
            self.assertEqual(search.main(["电影", "--provider", "baidu"]), 0)
            text = stdout.getvalue()
            summary = json.loads(text)
            self.assertNotIn(url, text)
            self.assertNotIn("1234", text)
            self.assertEqual(summary["total"], 1)
            self.assertEqual(summary["results"][0]["sources"], ["local", "pansou"])
            self.assertEqual(summary["sources"][2]["status"], "error")
            path = Path(summary["results_file"])
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            item = json.loads(path.read_text())["results"][0]
            self.assertEqual((item["url"], item["password"]), (url, "1234"))

    def test_all_failures_are_not_reported_as_no_results(self):
        stdout = io.StringIO()
        with patch.object(search, "fetch_source", side_effect=lambda source, keyword: (source, None, "HTTP 404")), contextlib.redirect_stdout(stdout):
            self.assertEqual(search.main(["电影"]), 1)
        self.assertIn("所有搜索源均不可用", json.loads(stdout.getvalue())["error"])

    def test_supported_share_hosts_and_non_share_pages(self):
        self.assertEqual(search.link_service("https://yun.baidu.com/s/example", "BAIDU"), "BAIDU")
        self.assertIsNone(search.link_service("https://pan.baidu.com/disk/home", "BAIDU"))
        self.assertIsNone(search.link_service("https://pan.quark.cn/account", "QUARK"))
        self.assertEqual(search.link_service("https://pan.baidu.com.attacker.example/s/bad", "BAIDU"), "OTHER")

    def test_same_share_password_forms_merge_but_distinct_links_remain(self):
        items = [{"name": "电影 4K", "links": [
            {"link": "https://pan.baidu.com/s/example?pwd=1234", "pwd": ""},
            {"link": "https://yun.baidu.com/s/example", "pwd": "1234"},
            {"link": "https://pan.baidu.com/s/example?pwd=5678", "pwd": ""},
            {"link": "https://pan.baidu.com/s/another", "pwd": "1234"},
            {"link": "https://pan.baidu.com/s/example?pwd=1234", "pwd": "5678"},
        ]}]
        results, _ = search.collect_results([("local", items, None)], "baidu")
        self.assertEqual(len(results), 4)
        self.assertEqual(results[0]["url"], "https://pan.baidu.com/s/example?pwd=1234")

    def test_relevance_ranks_late_matches_and_keeps_group_ids(self):
        items = [
            {"title": f"其他影片 {i}", "service": "BAIDU", "sources": ["local"]}
            for i in range(45)
        ]
        items.extend([
            {"title": "电影奥德赛 2026 4K", "service": "BAIDU", "sources": ["local"]},
            {"title": "电影奥德赛 2026 4K", "service": "BAIDU", "sources": ["pansou"]},
        ])
        summary, total = search.summarize(items, "奥德赛", "2026", "4k", 40)
        self.assertEqual(total, 46)
        self.assertEqual(summary[0]["ids"], [46, 47])
        self.assertEqual(summary[0]["sources"], ["local", "pansou"])
        self.assertEqual(len(summary), 40)

    def test_preferences_and_temporary_overrides(self):
        items = [{"name": name, "links": [{"link": f"https://pan.baidu.com/s/id{i}"}]} for i, name in enumerate(["电影 1080p", "电影 4K 中文字幕"])]
        def fetch(source, keyword):
            return source, items if source == "local" else [], None
        with tempfile.TemporaryDirectory() as directory, patch.object(search, "fetch_source", side_effect=fetch), patch.object(tempfile, "tempdir", directory), patch.object(search, "load_preferences", return_value={"resolution": "4k", "subtitles": "zh"}):
            for args, expected in [([], "电影 4K 中文字幕"), (["--resolution", "1080p", "--subtitles", "any"], "电影 1080p")]:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(search.main(["电影"] + args), 0)
                self.assertEqual(json.loads(output.getvalue())["results"][0]["title"], expected)

    def test_invalid_preferences_fail_before_network(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preferences.json"
            path.write_text('{"resolution":"invalid","subtitles":"zh"}')
            with patch.object(search, "PREFERENCES", path), patch.object(search, "fetch_source") as fetch, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    search.main(["电影"])
                fetch.assert_not_called()

    def test_empty_and_partial_responses_are_distinguished(self):
        responses = [("local", [], None), ("pansou", [], "搜索源可能只返回部分结果")]
        results, states = search.collect_results(responses, "all")
        self.assertEqual(results, [])
        self.assertEqual([state["status"] for state in states], ["ok", "partial"])

    def test_http_error_is_reported(self):
        error = HTTPError("https://search.aipan.me", 429, "rate limited", {}, None)
        with patch.object(search, "urlopen", side_effect=error):
            self.assertEqual(search.fetch_source("pansou", "电影"), ("pansou", None, "HTTP 429"))


class PanSouTests(unittest.TestCase):
    def setUp(self):
        mock = patch.object(search, "fetch_pansousuo", return_value=("pansousuo", None, "模拟失败"))
        mock.start()
        self.addCleanup(mock.stop)

    def test_wrapped_results_and_merged_links_are_normalized_and_deduplicated(self):
        data = {"code": 0, "data": {"results": [{"title": "电影 4K", "links": [{"type": "baidu", "url": "https://pan.baidu.com/s/example", "password": "1234"}]}], "merged_by_type": {"baidu": [{"url": "https://pan.baidu.com/s/example?pwd=1234", "password": "", "note": "电影 4K"}], "quark": [{"url": "https://pan.quark.cn/s/other", "note": "另一版本"}]}}}
        def respond(request, timeout):
            self.assertIn("kw=", request.full_url)
            self.assertEqual(timeout, 25)
            return io.BytesIO(json.dumps(data).encode())
        with patch.object(search, "urlopen", side_effect=respond):
            response = search.fetch_pansou("电影", "https://example.org/api/search")
        results, states = search.collect_results([response], "all")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["password"], "1234")
        self.assertEqual(states[0]["status"], "ok")

    def test_self_hosted_unwrapped_format_and_malformed_response(self):
        data = {"results": [{"title": "电影", "links": [{"type": "quark", "url": "https://pan.quark.cn/s/example"}]}]}
        with patch.object(search, "urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
            self.assertEqual(len(search.fetch_pansou("电影", "http://localhost:8888/api/search")[1]), 1)
        with patch.object(search, "urlopen", return_value=io.BytesIO(b'{"code":0,"data":{}}')):
            self.assertIsNone(search.fetch_pansou("电影", "https://example.org/api/search")[1])

    def test_pansou_failure_preserves_aipan_results(self):
        item = {"name": "电影", "links": [{"link": "https://pan.baidu.com/s/example"}]}
        def aipan(source, keyword):
            return source, [item] if source == "local" else [], None
        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, patch.object(tempfile, "tempdir", directory), patch.object(search, "fetch_source", side_effect=aipan), patch.object(search, "fetch_pansou", return_value=("pansou-direct", None, "HTTP 503")), contextlib.redirect_stdout(stdout):
            self.assertEqual(search.main(["电影"]), 0)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["total"], 1)
        self.assertEqual(next(x for x in result["sources"] if x["source"] == "pansou-direct")["status"], "error")
        self.assertNotIn("pan.baidu.com", stdout.getvalue())

    def test_cross_source_merge_and_aipan_failure(self):
        aipan = {"name": "电影", "links": [{"link": "https://pan.baidu.com/s/example", "pwd": "1234"}]}
        pansou = {"name": "电影 4K", "links": [{"link": "https://pan.baidu.com/s/example?pwd=1234"}]}
        results, _ = search.collect_results([("local", [aipan], None), ("pansou-direct", [pansou], None)], "baidu")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["sources"], ["local", "pansou-direct"])
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, patch.object(tempfile, "tempdir", directory), patch.object(search, "fetch_source", side_effect=lambda source, keyword: (source, None, "失败")), patch.object(search, "fetch_pansou", return_value=("pansou-direct", [pansou], None)), contextlib.redirect_stdout(output):
            self.assertEqual(search.main(["电影"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["total"], 1)
        self.assertEqual(next(x for x in result["sources"] if x["source"] == "pansou-direct")["status"], "ok")

    def test_source_selection_and_invalid_endpoint(self):
        with patch.object(search, "fetch_source") as aipan, patch.object(search, "fetch_pansou", return_value=("pansou-direct", [], None)) as pansou, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(search.main(["电影", "--source", "pansou"]), 0)
            aipan.assert_not_called()
            pansou.assert_called_once()
        with patch.object(search, "fetch_pansou") as pansou, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                search.main(["电影", "--pansou-url", "https://user:secret@example.com/api/search"])
            pansou.assert_not_called()


class PanSouSuoTests(unittest.TestCase):
    def test_two_pages_normalize_and_report_remaining_pages(self):
        def respond(request, timeout):
            self.assertEqual(timeout, 25)
            page = 2 if "p=2" in request.full_url else 1
            data = {"totalPages": 3, "blocked": False, "items": [{"title": f"电影 {page}", "pan": "baidu", "share_url": f"https://pan.baidu.com/s/id{page}", "access_code": "abcd"}]}
            return io.BytesIO(json.dumps(data).encode())
        with patch.object(search, "urlopen", side_effect=respond) as urlopen:
            result = search.fetch_pansousuo("电影")
        self.assertEqual(urlopen.call_count, 2)
        items, states = search.collect_results([result], "baidu")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["password"], "abcd")
        self.assertEqual(states[0]["status"], "partial")

    def test_blocked_and_second_page_error_are_not_silent(self):
        with patch.object(search, "urlopen", return_value=io.BytesIO(b'{"items":[],"blocked":true}')):
            result = search.fetch_pansousuo("电影")
        self.assertIsNone(result[1])
        self.assertIn("拦截", result[2])
        data = {"totalPages": 3, "items": [{"title": "电影", "pan": "quark", "share_url": "https://pan.quark.cn/s/example"}]}
        error = HTTPError("https://example.org", 429, "limited", {}, None)
        with patch.object(search, "urlopen", side_effect=[io.BytesIO(json.dumps(data).encode()), error]):
            result = search.fetch_pansousuo("电影")
        self.assertEqual(len(result[1]), 1)
        self.assertEqual(result[2], "HTTP 429")

    def test_deduplicate_across_services_and_keep_provenance(self):
        original = {"name": "电影", "links": [{"link": "https://pan.baidu.com/s/example?pwd=1234"}]}
        other = {"name": "电影 4K", "links": [{"link": "https://pan.baidu.com/s/example", "pwd": "1234", "service": "baidu"}]}
        items, _ = search.collect_results([("local", [original], None), ("pansousuo", [other], None)], "baidu")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["sources"], ["local", "pansousuo"])

    def test_source_selection_only_calls_pansousuo(self):
        with patch.object(search, "fetch_source") as aipan, patch.object(search, "fetch_pansou") as pansou, patch.object(search, "fetch_pansousuo", return_value=("pansousuo", [], None)) as pansousuo, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(search.main(["电影", "--source", "pansousuo"]), 0)
        aipan.assert_not_called()
        pansou.assert_not_called()
        pansousuo.assert_called_once()


if __name__ == "__main__":
    unittest.main()
