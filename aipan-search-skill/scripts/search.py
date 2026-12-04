#!/usr/bin/env python3
"""Search AIPAN and keep share URLs out of the result summary."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


ORIGIN = "https://search.aipan.me"
SOURCES = ("local", "pansou", "external-pan", "xiaokupan")
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_PANSOU_URL = "https://pansou.app/api/search"
PANSOUSUO_URL = "https://www.pansousuo.com/api/search"
PANSOUSUO_MAX_PAGES = 2
PREFERENCES = Path(__file__).resolve().parents[1] / "preferences.json"


def load_preferences():
    if not PREFERENCES.exists():
        return {"resolution": "any", "subtitles": "any"}
    data = json.loads(PREFERENCES.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("resolution") not in ("4k", "1080p", "720p", "any") or data.get("subtitles") not in ("zh", "any"):
        raise ValueError("偏好配置无效，请检查 preferences.json")
    return data


def fetch_source(source, keyword):
    request = Request(
        f"{ORIGIN}/api/sources/{source}",
        data=json.dumps({"name": keyword}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Referer": f"{ORIGIN}/",
            "User-Agent": "Mozilla/5.0 (compatible; AipanSearchSkill/1.0)",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=25) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return source, None, "响应过大"
        data = json.loads(raw)
    except HTTPError as error:
        return source, None, f"HTTP {error.code}"
    except (URLError, TimeoutError, OSError):
        return source, None, "网络请求失败或超时"
    except (ValueError, UnicodeDecodeError):
        return source, None, "响应不是有效的 JSON"

    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        return source, None, "响应格式不符合预期"
    code = data.get("code")
    if code not in (None, 200, 206):
        return source, None, f"搜索源返回错误代码 {code}" if isinstance(code, int) else "搜索源返回错误"
    return source, data["list"], "搜索源可能只返回部分结果" if code == 206 else None


def fetch_pansou(keyword, endpoint):
    source = "pansou-direct"
    request = Request(
        endpoint + "?" + urlencode({"kw": keyword, "res": "all", "src": "all"}),
        headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    try:
        with urlopen(request, timeout=25) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return source, None, "响应过大"
        data = json.loads(raw)
    except HTTPError as error:
        return source, None, f"HTTP {error.code}"
    except (URLError, TimeoutError, OSError):
        return source, None, "网络请求失败或超时"
    except (ValueError, UnicodeDecodeError):
        return source, None, "响应不是有效的 JSON"

    if not isinstance(data, dict):
        return source, None, "响应格式不符合预期"
    if "code" in data and data["code"] not in (0, 200):
        return source, None, "搜索源返回错误"
    payload = data.get("data", data)
    if not isinstance(payload, dict):
        return source, None, "响应格式不符合预期"
    results, merged = payload.get("results"), payload.get("merged_by_type")
    if not isinstance(results, list) and not isinstance(merged, dict):
        return source, None, "响应格式不符合预期"

    items = []
    for result in results if isinstance(results, list) else []:
        if not isinstance(result, dict) or not isinstance(result.get("links"), list):
            continue
        title = result.get("title") or result.get("content") or "未提供标题"
        if not isinstance(title, str):
            title = "未提供标题"
        for link in result["links"]:
            if not isinstance(link, dict) or not isinstance(link.get("url"), str):
                continue
            name = link.get("work_title") or title
            items.append({"name": name if isinstance(name, str) else title, "links": [{"link": link["url"], "pwd": link.get("password"), "service": link.get("type")}]})
    if isinstance(merged, dict):
        for service, links in merged.items():
            if not isinstance(links, list):
                continue
            for link in links:
                if not isinstance(link, dict) or not isinstance(link.get("url"), str):
                    continue
                name = link.get("note") or "未提供标题"
                items.append({"name": name if isinstance(name, str) else "未提供标题", "links": [{"link": link["url"], "pwd": link.get("password"), "service": service}]})
    return source, items, None


def fetch_pansousuo(keyword):
    source = "pansousuo"
    items = []
    for page in range(1, PANSOUSUO_MAX_PAGES + 1):
        request = Request(
            PANSOUSUO_URL + "?" + urlencode({"q": keyword, "p": page}),
            headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"},
        )
        try:
            with urlopen(request, timeout=25) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("响应过大")
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                raise ValueError("响应格式不符合预期")
            if data.get("blocked"):
                return source, items if page > 1 else None, "关键词被搜索源拦截"
        except HTTPError as error:
            issue = f"HTTP {error.code}"
            error.close()
        except (URLError, TimeoutError, OSError):
            issue = "网络请求失败或超时"
        except (ValueError, UnicodeDecodeError):
            issue = "响应无效或过大"
        else:
            issue = None
        if issue:
            return source, items if page > 1 else None, issue
        for item in data["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("share_url"), str):
                continue
            name = item.get("title") or item.get("work_title") or "未提供标题"
            items.append({"name": name if isinstance(name, str) else "未提供标题", "links": [{"link": item["share_url"], "pwd": item.get("access_code"), "service": item.get("pan")}]})
        pages = data.get("totalPages")
        if not isinstance(pages, int) or isinstance(pages, bool) or pages < 0:
            return source, items, "缺少分页信息，结果可能不完整"
        if page >= pages:
            return source, items, None
    return source, items, f"仅查询前 {PANSOUSUO_MAX_PAGES} 页，结果可能不完整"


def link_service(url, reported):
    if url.startswith("magnet:?"):
        return "MAGNET"
    if url.startswith("ed2k://"):
        return "ED2K"
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            return None
        host = parsed.hostname.lower()
    except ValueError:
        return None
    if host in ("pan.baidu.com", "yun.baidu.com", "pan.quark.cn"):
        if not re.fullmatch(r"/s/[A-Za-z0-9_-]+/?", parsed.path):
            return None
        return "QUARK" if host == "pan.quark.cn" else "BAIDU"
    reported = reported.upper() if isinstance(reported, str) else "OTHER"
    return reported if reported.isalnum() and reported not in ("BAIDU", "QUARK") else "OTHER"


def share_key(url, service, password):
    if service not in ("BAIDU", "QUARK"):
        return url, password
    parsed = urlsplit(url)
    params = parse_qsl(parsed.query, keep_blank_values=True)
    embedded = [value for name, value in params if name.lower() == "pwd"]
    if len(embedded) == 1 and (not password or password == embedded[0]):
        password = password or embedded[0]
        params = [(name, value) for name, value in params if name.lower() != "pwd"]
    host = "pan.baidu.com" if service == "BAIDU" else "pan.quark.cn"
    port = parsed.port
    if port and port not in (80 if parsed.scheme == "http" else 443,):
        host += f":{port}"
    canonical = urlunsplit(("https", host, parsed.path.rstrip("/"), urlencode(sorted(params)), parsed.fragment))
    return canonical, password


def collect_results(responses, provider):
    results = []
    seen = {}
    states = []
    for source, items, issue in responses:
        states.append({"source": source, "status": "error" if items is None else "partial" if issue else "ok", **({"message": issue} if issue else {})})
        for item in items or []:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("links"), list):
                continue
            title = re.sub(r"(?:https?://|magnet:\?|ed2k://)[^\s<>\"']+", "[链接已隐藏]", item["name"], flags=re.IGNORECASE)
            title = re.sub(r"(?:提取码|访问码|密[码碼]|password|pwd)\s*[:：=]?\s*[A-Za-z0-9]+", "[提取信息已隐藏]", title, flags=re.IGNORECASE).strip()
            if not title:
                continue
            for link in item["links"]:
                if not isinstance(link, dict) or not isinstance(link.get("link"), str):
                    continue
                url = link["link"].strip()
                service = link_service(url, link.get("service"))
                if not service or (provider != "all" and service.lower() != provider):
                    continue
                password = link.get("pwd") if isinstance(link.get("pwd"), str) else ""
                try:
                    key = share_key(url, service, password)
                except ValueError:
                    continue
                if key in seen:
                    if source not in seen[key]["sources"]:
                        seen[key]["sources"].append(source)
                    continue
                result = {"title": title, "service": service, "url": url, "password": password, "sources": [source]}
                results.append(result)
                seen[key] = result
    return results, states


def summarize(results, keyword, year, resolution, limit, subtitles="any"):
    groups = {}
    for index, item in enumerate(results, start=1):
        key = (item["title"].casefold(), item["service"])
        if key not in groups:
            groups[key] = {"id": index, "ids": [], "title": item["title"], "service": item["service"], "sources": []}
        group = groups[key]
        group["ids"].append(index)
        for source in item["sources"]:
            if source not in group["sources"]:
                group["sources"].append(source)

    terms = [term.casefold() for term in re.split(r"\s+", keyword.strip()) if term]
    quality_patterns = {"4k": r"(?:(?<![a-z0-9])4k(?![a-z0-9])|2160p|(?<![a-z0-9])uhd(?![a-z0-9]))", "1080p": r"1080p", "720p": r"720p"}

    def rank(group):
        title = group["title"].casefold()
        filters = int(bool(year and re.search(rf"(?<!\d){re.escape(year)}(?!\d)", title)))
        filters += int(bool(resolution and re.search(quality_patterns[resolution], title)))
        filters += int(subtitles == "zh" and bool(re.search(r"中文字幕|中英(?:双字|字幕)|简英|简中|中字", title)))
        return filters, sum(term in title for term in terms)

    ordered = sorted(groups.values(), key=rank, reverse=True)
    return ordered[:limit], len(ordered)


def main(argv=None):
    parser = argparse.ArgumentParser(description="搜索爱盼、PanSou 和盘搜索网盘资源")
    parser.add_argument("keyword", help="片名或搜索关键词")
    parser.add_argument("--provider", choices=("all", "baidu", "quark"), default="all")
    parser.add_argument("--source", choices=("all", "aipan", "pansou", "pansousuo"), default="all", help="搜索服务，默认同时搜索爱盼、PanSou 和盘搜索")
    parser.add_argument("--pansou-url", help="本次使用的 PanSou 搜索接口地址")
    parser.add_argument("--year", help="按标题中的年份优先展示")
    parser.add_argument("--resolution", choices=("4k", "1080p", "720p", "any"), help="本次清晰度偏好，any 表示不限")
    parser.add_argument("--subtitles", choices=("zh", "any"), help="本次字幕偏好，zh 为中文，any 表示不限")
    parser.add_argument("--limit", type=int, default=40, help="摘要最多展示的分组数，默认 40")
    args = parser.parse_args(argv)
    keyword = args.keyword.strip()
    if not keyword or args.limit < 1:
        parser.error("关键词不能为空，--limit 必须大于 0")
    if args.year and not re.fullmatch(r"\d{4}", args.year):
        parser.error("--year 必须为四位数字")
    try:
        preferences = load_preferences()
    except (OSError, ValueError) as error:
        parser.error(f"无法读取偏好配置：{error}")
    resolution = args.resolution or preferences["resolution"]
    subtitles = args.subtitles or preferences["subtitles"]
    pansou_url = args.pansou_url or preferences.get("pansou_url", DEFAULT_PANSOU_URL)
    if args.source in ("all", "pansou"):
        try:
            parsed = urlsplit(pansou_url)
            if not isinstance(pansou_url, str) or any(c.isspace() or ord(c) < 32 for c in pansou_url) or parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError
            parsed.port
        except (TypeError, ValueError):
            parser.error("PanSou 接口地址必须是无凭据、无查询参数的 HTTP(S) URL")

    with ThreadPoolExecutor(max_workers=len(SOURCES) + 2) as executor:
        futures = []
        if args.source in ("all", "aipan"):
            futures.extend(executor.submit(fetch_source, source, keyword) for source in SOURCES)
        if args.source in ("all", "pansou"):
            futures.append(executor.submit(fetch_pansou, keyword, pansou_url))
        if args.source in ("all", "pansousuo"):
            futures.append(executor.submit(fetch_pansousuo, keyword))
        responses = [future.result() for future in futures]
    results, states = collect_results(responses, args.provider)
    if all(state["status"] == "error" for state in states):
        print(json.dumps({"error": "所有搜索源均不可用", "sources": states}, ensure_ascii=False))
        return 1

    results_file = None
    if results:
        fd, results_file = tempfile.mkstemp(prefix="aipan-search-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump({"query": keyword, "results": results}, file, ensure_ascii=False)
    summary, groups_total = summarize(results, keyword, args.year, None if resolution == "any" else resolution, args.limit, subtitles)
    print(json.dumps({"query": keyword, "preferences": {"resolution": resolution, "subtitles": subtitles}, "total": len(results), "groups_total": groups_total, "results_file": results_file, "results": summary, "sources": states}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
