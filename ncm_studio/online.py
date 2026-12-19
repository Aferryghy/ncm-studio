"""Small, audited online client: official lyric-by-id, LRCLIB fallback, cover.

Cookies are only attached to the configured NetEase origin and are dropped on
redirects. They are never logged, cached, or included in exception messages.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import Settings
from .errors import CancelledTask, OnlineError
from .lyric_cleaner import is_pure_music_text, lyrics_meaningful
from .utils import atomic_write_bytes, atomic_write_json, read_json, sleep_with_cancel


MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_LYRICS_BYTES = 2 * 1024 * 1024
MAX_COVER_BYTES = 24 * 1024 * 1024
USER_AGENT = f"NCMStudio/{__version__} (Windows desktop music-library tool)"


def redact(text: str, cookie: str | None = None) -> str:
    """Remove cookies and common credential patterns from any loggable text."""
    out = text or ""
    if cookie:
        out = out.replace(cookie, "***")
    out = re.sub(r"(?i)(MUSIC_U|__csrf|NMTID|MUSIC_A|Set-Cookie|Cookie)\s*[=:]\s*[^\s,;]+", r"\1=***", out)
    out = re.sub(r"(?i)(authorization|token)\s*[=:]\s*[^\s,;]+", r"\1=***", out)
    return out


def _origin(url: str) -> tuple[str, str, int | None]:
    try:
        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError as exc:
        raise OnlineError("URL 无法解析", kind="blocked_url") from exc
    if scheme not in ("http", "https") or not host or parts.username is not None or parts.password is not None:
        raise OnlineError("已拒绝不安全的 URL（仅允许 http/https 且不允许内嵌凭据）", kind="blocked_url")
    if port is not None and port not in (80, 443):
        raise OnlineError("已拒绝非标准端口的 URL", kind="blocked_url")
    return scheme, host, port


def host_matches(host: str, suffixes: set[str] | tuple[str, ...]) -> bool:
    host = host.lower().rstrip(".")
    for raw in suffixes:
        s = raw.lower().strip(".")
        if host == s or host.endswith("." + s):
            return True
    return False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts: set[str] | tuple[str, ...]):
        super().__init__()
        self.allowed_hosts = set(allowed_hosts)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        try:
            scheme, host, _ = _origin(target)
        except OnlineError:
            return None
        if scheme not in ("http", "https") or not host_matches(host, self.allowed_hosts):
            return None
        new = super().redirect_request(req, fp, code, msg, headers, target)
        if new is not None:
            # Never forward credentials across a redirect.
            for h in list(new.header_items()):
                if h[0].lower() in ("cookie", "authorization"):
                    new.remove_header(h[0])
        return new


class _RateLimiter:
    def __init__(self, min_interval: float):
        self.min_interval = max(0.0, float(min_interval))
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self, cancel_event: threading.Event | None = None) -> None:
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.min_interval
        if delay > 0:
            sleep_with_cancel(delay, cancel_event)


@dataclass
class OnlineLyrics:
    provider: str
    kind: str  # found | instrumental | not_found | error
    raw_lrc: str | None = None
    translated_lrc: str | None = None
    roman_lrc: str | None = None
    song_id: str | None = None
    error_kind: str | None = None
    message: str | None = None
    from_cache: bool = False

    def public_dict(self) -> dict[str, Any]:
        return asdict(self)


class OnlineClient:
    def __init__(
        self,
        settings: Settings,
        *,
        cache_dir: str | Path | None = None,
        cover_host_suffixes: set[str] | tuple[str, ...] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ):
        self.settings = settings
        self.timeout = float(settings.request_timeout)
        self.retries = max(0, int(settings.online_retries))
        self.netease_base = settings.netease_api_base.rstrip("/")
        self.lrclib_base = settings.lrclib_api_base.rstrip("/")
        ne_scheme, ne_host, _ = _origin(self.netease_base)
        lr_scheme, lr_host, _ = _origin(self.lrclib_base)
        self._netease_hosts = {ne_host}
        self._lrclib_hosts = {lr_host}
        self._netease_scheme = ne_scheme
        self._lrclib_scheme = lr_scheme
        self.cover_hosts = set(cover_host_suffixes) if cover_host_suffixes is not None else {"music.126.net"}
        if cover_host_suffixes is not None and ne_host not in self.cover_hosts:
            # Explicit test/injection option only. Production never enables it.
            pass
        self._sleep = sleep_fn or time.sleep
        self._cancelled_sleep = sleep_with_cancel
        self._limiters = {
            "netease": _RateLimiter(settings.netease_min_interval),
            "lrclib": _RateLimiter(settings.lrclib_min_interval),
            "cover": _RateLimiter(0.1),
        }
        self._ssl = ssl.create_default_context()
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_ttl = int(settings.online_cache_ttl)
        self.cookie = (settings.cookie or "").strip()
        self.stats = {"requests": 0, "cache_hits": 0, "retries": 0}
        self._stats_lock = threading.Lock()
        self._cache_lock = threading.Lock()

    # ------------------------------------------------------------------ cache
    def _cache_path(self, kind: str, key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / kind / f"{key}.json"

    def _cache_get(self, kind: str, key: str) -> dict[str, Any] | None:
        p = self._cache_path(kind, key)
        if p is None or not p.is_file():
            return None
        try:
            with self._cache_lock:
                obj = read_json(p)
            if not isinstance(obj, dict) or not isinstance(obj.get("_cached_at"), (int, float)):
                return None
            if time.time() - obj["_cached_at"] > self.cache_ttl:
                return None
            with self._stats_lock:
                self.stats["cache_hits"] += 1
            return obj
        except Exception:
            return None

    def _cache_set(self, kind: str, key: str, value: dict[str, Any]) -> None:
        p = self._cache_path(kind, key)
        if p is None:
            return
        try:
            payload = dict(value)
            payload["_cached_at"] = time.time()
            with self._cache_lock:
                atomic_write_json(p, payload)
        except Exception:
            # A cache write failure must never fail conversion.
            pass

    # --------------------------------------------------------------- transport
    def _mark(self, name: str) -> None:
        with self._stats_lock:
            self.stats[name] = self.stats.get(name, 0) + 1

    def _read_limited(self, resp, max_bytes: int, cancel_event: threading.Event | None) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledTask()
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise OnlineError("响应超过大小上限", kind="invalid_response")
            chunks.append(chunk)
        return b"".join(chunks)

    def _open_once(
        self,
        url: str,
        *,
        headers: dict[str, str],
        allowed_hosts: set[str] | tuple[str, ...],
        max_bytes: int,
        cancel_event: threading.Event | None,
        attach_cookie: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        scheme, host, _ = _origin(url)
        if not host_matches(host, allowed_hosts):
            raise OnlineError("请求目标不在允许的域名白名单内", kind="blocked_url")
        hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.8,en;q=0.5"}
        hdrs.update(headers)
        if attach_cookie and self.cookie:
            # Deliberately overwrites any caller-supplied Cookie.
            hdrs["Cookie"] = self.cookie
        else:
            hdrs.pop("Cookie", None)
            hdrs.pop("cookie", None)
        req = urllib.request.Request(url, headers=hdrs, method="GET")
        handlers: list[Any] = [_SafeRedirectHandler(set(allowed_hosts)), urllib.request.HTTPSHandler(context=self._ssl)]
        opener = urllib.request.build_opener(*handlers)
        self._mark("requests")
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                status = int(getattr(resp, "status", resp.getcode()))
                body = self._read_limited(resp, max_bytes, cancel_event)
                return status, dict(resp.headers.items()), body
        except OnlineError:
            raise
        except urllib.error.HTTPError as exc:
            try:
                code = int(exc.code)
            except Exception:
                code = 0
            if code in (429,):
                raise OnlineError("服务限流（HTTP 429）", kind="rate_limited", status=code) from exc
            if code in (408, 425, 500, 502, 503, 504):
                raise OnlineError(f"服务暂不可用（HTTP {code}）", kind="http", status=code) from exc
            raise OnlineError(f"接口返回 HTTP {code}", kind="http", status=code) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise OnlineError("请求超时", kind="timeout") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise OnlineError("请求超时", kind="timeout") from exc
            if isinstance(reason, ssl.SSLError):
                raise OnlineError("TLS 握手失败", kind="network") from exc
            raise OnlineError("网络连接失败", kind="network") from exc
        except (ConnectionError, http.client.HTTPException, OSError) as exc:
            raise OnlineError("网络传输中断", kind="network") from exc

    def _retry_delay(self, attempt: int) -> float:
        return min(2.0, 0.35 * (2**attempt))

    def _request(
        self,
        base: str,
        path: str,
        *,
        params: dict[str, Any] | None,
        allowed_hosts: set[str],
        bucket: str,
        headers: dict[str, str] | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        cancel_event: threading.Event | None = None,
        attach_cookie: bool = False,
        on_not_found: str | None = None,
    ) -> bytes:
        qs = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None}, doseq=False)
        url = base + path + (("?" + qs) if qs else "")
        # Validate before touching rate limit or network.
        _, host, _ = _origin(url)
        if not host_matches(host, allowed_hosts):
            raise OnlineError("请求目标不在允许的域名白名单内", kind="blocked_url")
        last: OnlineError | None = None
        for attempt in range(self.retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledTask()
            self._limiters[bucket].wait(cancel_event)
            try:
                status, _, body = self._open_once(
                    url,
                    headers=headers or {},
                    allowed_hosts=allowed_hosts,
                    max_bytes=max_bytes,
                    cancel_event=cancel_event,
                    attach_cookie=attach_cookie and host in self._netease_hosts,
                )
                if status == 404 and on_not_found is not None:
                    raise OnlineError(on_not_found, kind="not_found", status=404, retryable=False)
                if status < 200 or status >= 300:
                    raise OnlineError(f"接口返回 HTTP {status}", kind="http", status=status)
                return body
            except OnlineError as exc:
                last = exc
                retryable = bool(exc.retryable and exc.kind not in ("blocked_url", "not_found"))
                if not retryable or attempt >= self.retries:
                    raise
                self._mark("retries")
                self._cancelled_sleep(self._retry_delay(attempt), cancel_event)
        assert last is not None
        raise last

    def _json(self, base: str, path: str, **kwargs: Any) -> Any:
        body = self._request(base, path, **kwargs)
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OnlineError("接口返回的不是有效 JSON", kind="invalid_response") from exc

    # --------------------------------------------------------------- NetEase
    def _netease_json(
        self,
        path: str,
        params: dict[str, Any] | None,
        *,
        cancel_event: threading.Event | None,
        max_bytes: int = MAX_JSON_BYTES,
    ) -> dict[str, Any]:
        data = self._json(
            self.netease_base,
            path,
            params=params,
            allowed_hosts=set(self._netease_hosts),
            bucket="netease",
            headers={"Referer": "https://music.163.com/", "Accept": "application/json, text/plain, */*"},
            max_bytes=max_bytes,
            cancel_event=cancel_event,
            attach_cookie=True,
        )
        if not isinstance(data, dict):
            raise OnlineError("网易云接口响应结构异常", kind="invalid_response")
        code = data.get("code", 200)
        if code not in (200, "200"):
            if code in (-460, 405, 509):
                raise OnlineError(
                    f"网易云接口风控/限流（code={code}）；可稍后重试或在设置中提供有效 Cookie",
                    kind="http",
                    status=int(code) if isinstance(code, int) else None,
                    retryable=False,
                )
            if code in (301, -1):
                raise OnlineError(f"网易云接口要求登录或参数失效（code={code}）", kind="api_error", status=code, retryable=False)
            raise OnlineError(f"网易云接口返回 code={code}", kind="api_error", status=code, retryable=False)
        return data

    def fetch_netease_lyrics(self, song_id: str, cancel_event: threading.Event | None = None) -> OnlineLyrics:
        song_id = str(song_id).strip()
        if not song_id.isdigit() or int(song_id) <= 0:
            return OnlineLyrics("netease", "error", error_kind="invalid_song_id", message="songId 非法")
        cpath = self._cache_get("netease_lyrics", song_id)
        if cpath is not None:
            try:
                return OnlineLyrics(
                    provider="netease",
                    kind=cpath["kind"],
                    raw_lrc=cpath.get("raw_lrc"),
                    translated_lrc=cpath.get("translated_lrc"),
                    roman_lrc=cpath.get("roman_lrc"),
                    song_id=song_id,
                    from_cache=True,
                )
            except Exception:
                pass
        try:
            data = self._netease_json(
                "/api/song/lyric",
                {"id": song_id, "lv": -1, "kv": -1, "tv": -1, "rv": -1, "v": -1},
                cancel_event=cancel_event,
                max_bytes=MAX_LYRICS_BYTES,
            )
            lrc_obj = data.get("lrc") if isinstance(data.get("lrc"), dict) else {}
            t_obj = data.get("tlyric") if isinstance(data.get("tlyric"), dict) else {}
            r_obj = data.get("romalrc") if isinstance(data.get("romalrc"), dict) else {}
            raw = lrc_obj.get("lyric") if isinstance(lrc_obj.get("lyric"), str) else None
            trans = t_obj.get("lyric") if isinstance(t_obj.get("lyric"), str) else None
            roma = r_obj.get("lyric") if isinstance(r_obj.get("lyric"), str) else None
            if trans and raw and trans.strip() == raw.strip():
                trans = None
            if trans is not None and not trans.strip():
                trans = None
            if roma is not None and not roma.strip():
                roma = None
            nolyric = bool(data.get("nolyric") or lrc_obj.get("nolyric") or data.get("pureMusic") or lrc_obj.get("pureMusic"))
            if nolyric and not lyrics_meaningful(raw or ""):
                out = OnlineLyrics("netease", "instrumental", raw_lrc=raw, song_id=song_id)
            elif raw is None or not raw.strip():
                # Valid empty response: the service answered but has no lyric.
                uncollected = bool(data.get("uncollected") or lrc_obj.get("uncollected"))
                out = OnlineLyrics("netease", "not_found", song_id=song_id, message="官方暂无歌词" if not uncollected else "官方未收录歌词")
            elif is_pure_music_text(raw):
                out = OnlineLyrics("netease", "instrumental", raw_lrc=raw, song_id=song_id)
            else:
                out = OnlineLyrics("netease", "found", raw_lrc=raw, translated_lrc=trans, roman_lrc=roma, song_id=song_id)
            if out.kind in ("found", "instrumental"):
                self._cache_set(
                    "netease_lyrics",
                    song_id,
                    {"kind": out.kind, "raw_lrc": out.raw_lrc, "translated_lrc": out.translated_lrc, "roman_lrc": out.roman_lrc},
                )
            return out
        except CancelledTask:
            raise
        except OnlineError as exc:
            return OnlineLyrics(
                "netease",
                "error",
                song_id=song_id,
                error_kind=exc.kind,
                message=redact(str(exc), self.cookie),
            )

    def search_netease_songs(self, query: str, cancel_event: threading.Event | None = None, limit: int = 15) -> list[dict[str, Any]]:
        query = " ".join((query or "").split()).strip()
        if not query:
            return []
        data = self._netease_json(
            "/api/search/get/web",
            {"s": query, "type": 1, "limit": max(1, min(30, int(limit))), "offset": 0},
            cancel_event=cancel_event,
        )
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        songs = result.get("songs") if isinstance(result.get("songs"), list) else []
        out: list[dict[str, Any]] = []
        for s in songs:
            if not isinstance(s, dict):
                continue
            sid = s.get("id")
            if sid is None:
                continue
            artists: list[str] = []
            if isinstance(s.get("ar"), list):
                for a in s["ar"]:
                    if isinstance(a, dict) and isinstance(a.get("name"), str):
                        artists.append(a["name"])
            elif isinstance(s.get("artists"), list):
                for a in s["artists"]:
                    if isinstance(a, dict) and isinstance(a.get("name"), str):
                        artists.append(a["name"])
            album = ""
            if isinstance(s.get("al"), dict) and isinstance(s["al"].get("name"), str):
                album = s["al"]["name"]
            elif isinstance(s.get("album"), dict) and isinstance(s["album"].get("name"), str):
                album = s["album"]["name"]
            dt = s.get("dt") if s.get("dt") is not None else s.get("duration")
            duration_ms = int(dt) if isinstance(dt, (int, float)) and not isinstance(dt, bool) and dt > 0 else None
            aliases: list[str] = []
            for key in ("alias", "alia", "tns"):
                v = s.get(key)
                if isinstance(v, list):
                    aliases.extend(x for x in v if isinstance(x, str))
            out.append(
                {
                    "source": "netease_search",
                    "id": str(sid),
                    "title": s.get("name") if isinstance(s.get("name"), str) else "",
                    "artists": artists,
                    "album": album,
                    "duration_ms": duration_ms,
                    "aliases": aliases,
                    "raw_lrc": None,
                    "translated_lrc": None,
                    "instrumental": False,
                }
            )
        return out

    def fetch_netease_song_detail(self, song_id: str, cancel_event: threading.Event | None = None) -> dict[str, Any]:
        """Fetch the exact catalog entry for one songId (no fuzzy search).

        Used only to locate the official album picture when NCM metadata has
        no albumPic URL. Raises OnlineError on transport/API failure.
        """
        song_id = str(song_id).strip()
        if not song_id.isdigit() or int(song_id) <= 0:
            raise OnlineError("songId 非法", kind="api_error", retryable=False)
        cached = self._cache_get("netease_song_detail", song_id)
        if cached is not None and isinstance(cached.get("detail"), dict):
            detail = dict(cached["detail"])
            detail["from_cache"] = True
            return detail
        data = self._netease_json(
            "/api/song/detail",
            {"ids": json.dumps([int(song_id)])},
            cancel_event=cancel_event,
        )
        songs = data.get("songs") if isinstance(data.get("songs"), list) else []
        song = songs[0] if songs and isinstance(songs[0], dict) else {}
        pic_url: str | None = None
        for key in ("album", "al"):
            obj = song.get(key)
            if isinstance(obj, dict) and isinstance(obj.get("picUrl") or obj.get("picUrlStr"), str):
                pic_url = obj.get("picUrl") or obj.get("picUrlStr")
                break
        if not pic_url:
            pic_url = song.get("picUrl") if isinstance(song.get("picUrl"), str) else None
        detail = {
            "id": song_id,
            "pic_url": pic_url,
            "album": (song.get("album") or {}).get("name") if isinstance(song.get("album"), dict) else None,
            "title": song.get("name") if isinstance(song.get("name"), str) else None,
            "from_cache": False,
        }
        if pic_url:
            self._cache_set("netease_song_detail", song_id, {"detail": {k: v for k, v in detail.items() if k != "from_cache"}})
        return detail

    # ---------------------------------------------------------------- covers
    def validate_cover_url(self, url: str) -> str:
        scheme, host, _ = _origin(url)
        if not host_matches(host, self.cover_hosts):
            raise OnlineError("封面地址不在允许的网易图片域名内", kind="blocked_url")
        parts = urllib.parse.urlsplit(url)
        if parts.fragment:
            url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
        # Upgrade plain HTTP image links to HTTPS.
        if url.lower().startswith("http://"):
            url = "https://" + url[7:]
        # Re-check after scheme upgrade.
        _origin(url)
        return url

    def download_cover(self, url: str, cancel_event: threading.Event | None = None) -> dict[str, Any]:
        safe = self.validate_cover_url(url)
        key = hashlib.sha256(safe.encode("utf-8")).hexdigest()
        cached = self._cache_get("covers", key)
        if cached is not None and isinstance(cached.get("data_b64"), str):
            try:
                data = base64.b64decode(cached["data_b64"], validate=True)
                return {
                    "data": data,
                    "content_type": cached.get("content_type"),
                    "url": safe,
                    "source_url": safe,
                    "from_cache": True,
                }
            except Exception:
                pass
        parts = urllib.parse.urlsplit(safe)
        base = f"{parts.scheme}://{parts.netloc}"
        path = parts.path + (("?" + parts.query) if parts.query else "")
        data = self._request(
            base,
            path,
            params=None,
            allowed_hosts=set(self.cover_hosts),
            bucket="cover",
            headers={"Referer": "https://music.163.com/", "Accept": "image/*,*/*;q=0.5"},
            max_bytes=MAX_COVER_BYTES,
            cancel_event=cancel_event,
            attach_cookie=False,
        )
        # Cache only modest-sized verified images; image validation happens in covers.py.
        if len(data) <= 12 * 1024 * 1024:
            self._cache_set("covers", key, {"data_b64": base64.b64encode(data).decode("ascii"), "content_type": None})
        return {"data": data, "content_type": None, "url": safe, "source_url": safe, "from_cache": False}

    # ---------------------------------------------------------------- LRCLIB
    def search_lrclib(
        self,
        track_name: str,
        artist_name: str,
        *,
        album_name: str | None = None,
        duration_s: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"track_name": track_name, "artist_name": artist_name}
        if album_name:
            params["album_name"] = album_name
        key = hashlib.sha256(json.dumps([track_name, artist_name, album_name], ensure_ascii=False).encode("utf-8")).hexdigest()
        cached = self._cache_get("lrclib_search", key)
        if cached is not None and isinstance(cached.get("candidates"), list):
            return cached["candidates"]
        data = self._json(
            self.lrclib_base,
            "/search",
            params=params,
            allowed_hosts=set(self._lrclib_hosts),
            bucket="lrclib",
            headers={"Accept": "application/json"},
            cancel_event=cancel_event,
            attach_cookie=False,
        )
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            raise OnlineError("LRCLIB 搜索响应结构异常", kind="invalid_response")
        out: list[dict[str, Any]] = []
        for item in data[:40]:
            if not isinstance(item, dict):
                continue
            rid = item.get("id")
            synced = item.get("syncedLyrics") if isinstance(item.get("syncedLyrics"), str) else None
            plain = item.get("plainLyrics") if isinstance(item.get("plainLyrics"), str) else None
            dur = item.get("duration")
            dur_s = int(round(float(dur))) if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0 else None
            out.append(
                {
                    "source": "lrclib",
                    "id": str(rid) if rid is not None else None,
                    "title": item.get("trackName") if isinstance(item.get("trackName"), str) else "",
                    "artists": [item["artistName"]] if isinstance(item.get("artistName"), str) and item.get("artistName") else [],
                    "album": item.get("albumName") if isinstance(item.get("albumName"), str) else "",
                    "duration_s": dur_s,
                    "duration_ms": dur_s * 1000 if dur_s is not None else None,
                    "instrumental": bool(item.get("instrumental")),
                    "raw_lrc": synced,
                    "plain_lyrics": plain,
                    "translated_lrc": None,
                }
            )
        self._cache_set("lrclib_search", key, {"candidates": out})
        return out
