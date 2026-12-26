"""免 Key 优先的联网搜索与网页正文读取服务（纯 Python 标准库，无额外依赖）。

搜索策略（provider="auto"）：
1. 优先使用 Bing 网页搜索（国内直连和海外环境均可用，中文结果友好）；
2. 若 Bing 无结果或失败，自动回退到 DuckDuckGo HTML 搜索；
3. 预留扩展点：可按需切换 provider="bing" / "duckduckgo"。

安全边界：
- 只允许 http/https 协议，读取网页前校验目标地址不是本机/内网/链路本地 IP（防 SSRF）；
- 重定向同样经过安全校验；响应大小与正文长度均有严格上限。
"""

from __future__ import annotations

import base64
import gzip
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Callable, Optional

MAX_QUERY_CHARS = 300
MAX_SEARCH_RESULTS = 8
MAX_SEARCH_BYTES = 512 * 1024
MAX_FETCH_BYTES = 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 12.0
DEFAULT_FETCH_MAX_CHARS = 3000

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)


class WebSearchError(RuntimeError):
    """搜索或网页抓取失败。"""


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


@dataclass(frozen=True)
class SearchResponse:
    query: str
    provider: str
    results: tuple[SearchResult, ...]


@dataclass(frozen=True)
class WebpageContent:
    url: str
    title: str
    text: str
    truncated: bool


def _is_forbidden_ip(ip_obj) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_url(
    url: str,
    *,
    resolver: Optional[Callable[[str, int], list]] = None,
) -> str:
    """校验 URL 仅指向公网 http/https 目标，拒绝本机与内网地址。"""
    cleaned = str(url or "").strip()
    if not cleaned or len(cleaned) > 2000:
        raise WebSearchError("网址无效或过长")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise WebSearchError("只支持访问 http 或 https 网址")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise WebSearchError("网址缺少主机名")
    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith((".local", ".internal")):
        raise WebSearchError("不允许访问本机或内网地址")

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            raise WebSearchError("不允许访问本机或内网地址")
        return cleaned

    resolve_fn = resolver or (lambda host, port: socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = resolve_fn(hostname, port)
    except OSError as exc:
        raise WebSearchError(f"无法解析域名 {hostname}: {exc}") from None
    if not infos:
        raise WebSearchError(f"无法解析域名 {hostname}")

    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = sockaddr[0].split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if _is_forbidden_ip(resolved_ip):
            raise WebSearchError("不允许访问本机或内网地址")
    return cleaned


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, resolver=None):
        super().__init__()
        self._resolver = resolver

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_url(newurl, resolver=self._resolver)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _decode_body(raw: bytes, content_encoding: str, content_type: str) -> str:
    encoding_header = (content_encoding or "").lower()
    data = raw
    if "gzip" in encoding_header:
        try:
            data = gzip.decompress(raw)
        except OSError:
            data = raw
    elif "deflate" in encoding_header:
        try:
            data = zlib.decompress(raw)
        except zlib.error:
            try:
                data = zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error:
                data = raw

    charset = None
    match = re.search(r"charset=([^\s;\"']+)", content_type or "", re.IGNORECASE)
    if match:
        charset = match.group(1).strip()
    if not charset:
        head = data[:4096].decode("ascii", errors="ignore")
        meta = re.search(r"<meta[^>]+charset=[\"']?([a-zA-Z0-9._-]+)", head, re.IGNORECASE)
        if meta:
            charset = meta.group(1).strip()

    for candidate in (charset, "utf-8", "gb18030"):
        if not candidate:
            continue
        try:
            return data.decode(candidate)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _http_get_text(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = MAX_SEARCH_BYTES,
    resolver=None,
    headers: Optional[dict[str, str]] = None,
) -> tuple[str, str, str]:
    """返回 (最终 URL, Content-Type, 文本正文)。"""
    safe_url = validate_public_url(url, resolver=resolver)
    req_headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        req_headers.update(headers)
    request = urllib.request.Request(safe_url, headers=req_headers, method="GET")
    opener = urllib.request.build_opener(_SafeRedirectHandler(resolver=resolver))
    try:
        with opener.open(request, timeout=timeout) as response:
            final_url = response.geturl() or safe_url
            content_type = response.headers.get("Content-Type", "")
            content_encoding = response.headers.get("Content-Encoding", "")
            raw = response.read(max_bytes + 1)
    except WebSearchError:
        raise
    except urllib.error.HTTPError as exc:
        raise WebSearchError(f"网页返回错误状态码（{exc.code}）") from None
    except urllib.error.URLError as exc:
        raise WebSearchError(f"网络请求失败：{exc.reason}") from None
    except TimeoutError:
        raise WebSearchError("网络请求超时") from None
    except OSError as exc:
        raise WebSearchError(f"网络请求失败：{exc}") from None

    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    return final_url, content_type, _decode_body(raw, content_encoding, content_type)


def _clean_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _decode_bing_redirect(href: str) -> str:
    """将 Bing 的 /ck/a?...&u=a1<base64> 重定向链接还原为真实网址。"""
    href = (href or "").strip()
    if not href:
        return ""
    parsed = urllib.parse.urlsplit(href)
    if parsed.path.startswith("/ck/a"):
        params = urllib.parse.parse_qs(parsed.query)
        encoded_list = params.get("u") or []
        if encoded_list:
            token = encoded_list[0]
            if token.startswith("a1"):
                payload = token[2:]
                padding = "=" * (-len(payload) % 4)
                try:
                    decoded = base64.urlsafe_b64decode(payload + padding).decode("utf-8", errors="ignore")
                    if decoded.startswith(("http://", "https://")):
                        return decoded
                except ValueError:
                    pass
    return href


def _decode_ddg_redirect(href: str) -> str:
    """将 DuckDuckGo 的 //duckduckgo.com/l/?uddg=... 还原为真实网址。"""
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlsplit(href)
    params = urllib.parse.parse_qs(parsed.query)
    uddg = params.get("uddg")
    if uddg and uddg[0].startswith(("http://", "https://")):
        return uddg[0]
    return href


class _BingResultParser(HTMLParser):
    """解析 Bing 搜索结果页中的 <li class="b_algo"> 条目。"""

    def __init__(self, limit: int):
        super().__init__(convert_charrefs=True)
        self.limit = limit
        self.results: list[SearchResult] = []
        self._in_algo = False
        self._algo_depth = 0
        self._in_h2 = False
        self._in_title_link = False
        self._in_snippet = False
        self._snippet_depth = 0
        self._title_parts: list[str] = []
        self._snippet_parts: list[str] = []
        self._href = ""

    def handle_starttag(self, tag, attrs):
        if len(self.results) >= self.limit:
            return
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())

        if tag == "li" and "b_algo" in classes and not self._in_algo:
            self._in_algo = True
            self._algo_depth = 1
            self._in_h2 = False
            self._in_title_link = False
            self._in_snippet = False
            self._snippet_depth = 0
            self._title_parts = []
            self._snippet_parts = []
            self._href = ""
            return

        if not self._in_algo:
            return

        if tag == "li":
            self._algo_depth += 1
        elif tag == "h2":
            self._in_h2 = True
        elif tag == "a" and self._in_h2 and not self._href:
            self._href = attr_map.get("href", "")
            self._in_title_link = True
        elif tag == "p" and not self._snippet_parts and not self._in_h2:
            self._in_snippet = True
            self._snippet_depth = 1
        elif self._in_snippet:
            self._snippet_depth += 1

    def handle_endtag(self, tag):
        if not self._in_algo:
            return
        if tag == "a" and self._in_title_link:
            self._in_title_link = False
        elif tag == "h2":
            self._in_h2 = False
        elif self._in_snippet:
            self._snippet_depth -= 1
            if self._snippet_depth <= 0:
                self._in_snippet = False
        elif tag == "li":
            self._algo_depth -= 1
            if self._algo_depth <= 0:
                self._flush_item()
                self._in_algo = False

    def handle_data(self, data):
        if self._in_title_link:
            self._title_parts.append(data)
        elif self._in_snippet:
            self._snippet_parts.append(data)

    def _flush_item(self):
        title = _clean_whitespace("".join(self._title_parts))
        url = _decode_bing_redirect(self._href)
        snippet = _clean_whitespace("".join(self._snippet_parts))
        if title and url.startswith(("http://", "https://")):
            self.results.append(SearchResult(title=title[:200], url=url[:500], snippet=snippet[:360]))


class _DuckDuckGoResultParser(HTMLParser):
    """解析 DuckDuckGo HTML 版搜索结果。"""

    def __init__(self, limit: int):
        super().__init__(convert_charrefs=True)
        self.limit = limit
        self.results: list[SearchResult] = []
        self._in_title = False
        self._in_snippet = False
        self._current_title: list[str] = []
        self._current_url = ""
        self._current_snippet: list[str] = []

    def handle_starttag(self, tag, attrs):
        if len(self.results) >= self.limit:
            return
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())

        if tag == "a" and "result__a" in classes:
            self._flush_pending()
            self._current_url = _decode_ddg_redirect(attr_map.get("href", ""))
            self._current_title = []
            self._current_snippet = []
            self._in_title = True
        elif "result__snippet" in classes and self._current_url:
            self._in_snippet = True

    def handle_endtag(self, tag):
        if tag == "a" and self._in_title:
            self._in_title = False
        elif self._in_snippet and tag in ("a", "div", "span", "td"):
            self._in_snippet = False
            self._flush_pending()

    def handle_data(self, data):
        if self._in_title:
            self._current_title.append(data)
        elif self._in_snippet:
            self._current_snippet.append(data)

    def close(self):
        self._flush_pending()
        super().close()

    def _flush_pending(self):
        if not self._current_url or len(self.results) >= self.limit:
            self._current_url = ""
            return
        title = _clean_whitespace("".join(self._current_title))
        snippet = _clean_whitespace("".join(self._current_snippet))
        url = self._current_url
        self._current_url = ""
        self._current_title = []
        self._current_snippet = []
        if title and url.startswith(("http://", "https://")):
            self.results.append(SearchResult(title=title[:200], url=url[:500], snippet=snippet[:360]))


def parse_bing_results(html_text: str, limit: int = 5) -> list[SearchResult]:
    parser = _BingResultParser(limit)
    parser.feed(html_text)
    parser.close()
    return parser.results


def parse_duckduckgo_results(html_text: str, limit: int = 5) -> list[SearchResult]:
    parser = _DuckDuckGoResultParser(limit)
    parser.feed(html_text)
    parser.close()
    return parser.results


def search_web(
    query: str,
    *,
    max_results: int = 5,
    provider: str = "auto",
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    fetcher: Optional[Callable[..., tuple[str, str, str]]] = None,
) -> SearchResponse:
    """执行免 Key 联网搜索；provider 支持 auto / bing / duckduckgo。"""
    cleaned = _clean_whitespace(query)[:MAX_QUERY_CHARS]
    if not cleaned:
        raise WebSearchError("搜索关键词不能为空")
    limit = max(1, min(MAX_SEARCH_RESULTS, int(max_results)))
    http_get = fetcher or _http_get_text

    mode = (provider or "auto").strip().lower()
    if mode == "bing":
        order = ("bing",)
    elif mode == "duckduckgo":
        order = ("duckduckgo",)
    else:
        order = ("bing", "duckduckgo")

    errors: list[str] = []
    encoded = urllib.parse.quote_plus(cleaned)
    for engine in order:
        try:
            if engine == "bing":
                url = f"https://cn.bing.com/search?q={encoded}&count={limit + 3}&setlang=zh-Hans"
                _, _, html_text = http_get(url, timeout=timeout, max_bytes=MAX_SEARCH_BYTES)
                results = parse_bing_results(html_text, limit=limit)
            else:
                url = f"https://html.duckduckgo.com/html/?q={encoded}"
                _, _, html_text = http_get(url, timeout=timeout, max_bytes=MAX_SEARCH_BYTES)
                results = parse_duckduckgo_results(html_text, limit=limit)
            if results:
                return SearchResponse(query=cleaned, provider=engine, results=tuple(results))
            errors.append(f"{engine} 未返回有效结果")
        except WebSearchError as exc:
            errors.append(f"{engine}: {exc}")

    return SearchResponse(query=cleaned, provider=order[-1], results=()) if not errors else _handle_empty_or_error(
        cleaned, order[-1], errors
    )


def _handle_empty_or_error(query: str, last_engine: str, errors: list[str]) -> SearchResponse:
    # 如果至少有一个引擎成功连上只是没搜到内容，返回空结果而不是抛错；全部网络失败则报错。
    if any("未返回有效结果" in item for item in errors):
        return SearchResponse(query=query, provider=last_engine, results=())
    raise WebSearchError("联网搜索失败：" + "；".join(errors))


class _ReadableTextExtractor(HTMLParser):
    """提取 HTML 页面标题和可读正文，跳过脚本、样式和导航噪音。"""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
    _BLOCK_TAGS = {
        "p", "div", "section", "article", "main", "header", "footer", "li",
        "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag_l = tag.lower()
        if tag_l in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag_l == "title":
            self._in_title = True
        elif tag_l in self._BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        tag_l = tag.lower()
        if tag_l in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if tag_l == "title":
            self._in_title = False
        elif not self._skip_depth and tag_l in self._BLOCK_TAGS:
            self.chunks.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.chunks.append(data)

    def extract(self) -> tuple[str, str]:
        title = _clean_whitespace("".join(self.title_parts))[:200]
        raw_lines = "".join(self.chunks).splitlines()
        lines = [_clean_whitespace(line) for line in raw_lines]
        lines = [line for line in lines if line]
        return title, "\n".join(lines)


def extract_readable_text(html_text: str) -> tuple[str, str]:
    parser = _ReadableTextExtractor()
    parser.feed(html_text)
    parser.close()
    return parser.extract()


def fetch_webpage(
    url: str,
    *,
    max_chars: int = DEFAULT_FETCH_MAX_CHARS,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    fetcher: Optional[Callable[..., tuple[str, str, str]]] = None,
) -> WebpageContent:
    """抓取指定公网网页并提取纯文本内容。"""
    limit = max(200, min(8000, int(max_chars)))
    http_get = fetcher or _http_get_text
    final_url, content_type, body = http_get(url, timeout=timeout, max_bytes=MAX_FETCH_BYTES)
    lower_ct = (content_type or "").lower()
    if any(kind in lower_ct for kind in ("text/plain", "application/json", "text/markdown")):
        title = ""
        text = body.strip()
    elif lower_ct and not any(kind in lower_ct for kind in ("text/html", "application/xhtml", "xml", "text/")):
        raise WebSearchError(f"不支持读取该类型的页面（{content_type.split(';', 1)[0]}）")
    else:
        title, text = extract_readable_text(body)

    truncated = len(text) > limit
    if truncated:
        text = text[:limit].rstrip() + "……"
    return WebpageContent(url=final_url, title=title, text=text, truncated=truncated)
