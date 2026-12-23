"""
------------
- ytdlp.py -
------------

The yt-dlp downloader: yt-dlp's Python API, run in a worker process of its own (61.7). A new
YoutubeDL is made for every probe and download; cancelling ends the worker.
"""

# System Imports
import functools
import logging
import urllib.request
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal, TypedDict, cast

# Package Imports
import yt_dlp
from pydantic import BaseModel, ConfigDict, Field, JsonValue, NonNegativeInt, PositiveInt
from yt_dlp.extractor import gen_extractor_classes
from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.networking import Response
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import DownloadCancelled
from yt_dlp.utils import DownloadError as YtDlpDownloadError

# Local Imports
from udl.errors import Cancelled, DownloadError
from udl.plugins.downloaders.base import (
    CancelToken,
    Cookie,
    DownloadContext,
    Downloader,
    DownloaderOptions,
    DownloadProgress,
    DownloadResult,
    FilenameTemplate,
    HttpURL,
    MatchResult,
    MediaCandidate,
    MediaKind,
    ProbeContext,
    ProbeResult,
    ProgressSink,
    template_parts,
)
from udl.plugins.downloaders.errors import ytdlp_error
from udl.plugins.downloaders.worker import run_worker
from udl.plugins.requirements import Requirement

if TYPE_CHECKING:
    from yt_dlp import _YoutubeDLOptions  # pyright: ignore[reportPrivateUsage]

log = logging.getLogger(__name__)

# How sure a probe is: a site's own extractor knows the site; the generic one is guessing.
_SITE_EXTRACTOR: Final[float] = 0.9
_GENERIC_EXTRACTOR: Final[float] = 0.3
_DEFAULT_OUTTMPL: Final[str] = "%(title)s [%(id)s].%(ext)s"


class YtDlpOptions(DownloaderOptions):
    """[tools.yt-dlp] in the config."""

    format: str | None = None  # yt-dlp's format selector, e.g. "bv*+ba/b"; None: its default
    noplaylist: bool = False  # for a video in a playlist, download just the video
    retries: NonNegativeInt = 3
    socket_timeout: PositiveInt = 30
    # Anything else, passed to YoutubeDL as-is (see `yt_dlp.YoutubeDL`'s docstring); it wins
    # over everything udl sets.
    params: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])


# The parts of yt-dlp's info dict that udl reads.
class _RequestedDownload(TypedDict, total=False):
    filepath: str


class _Info(TypedDict, total=False):
    id: str
    title: str
    ext: str
    url: str
    webpage_url: str
    protocol: str
    filesize: int | None
    filesize_approx: int | None
    entries: list[_Info | None]
    requested_downloads: list[_RequestedDownload]


class YtDlpLogger:
    """Sends yt-dlp's output to udl's log: its warnings as info, the rest as debug (its errors
    are raised as well). In a worker, each line is sent to the parent over the protocol."""

    def __init__(
        self,
        ydl: object = None,  # (the YoutubeDL it logs for)
        emit: Callable[[str, str], None] | None = None,
    ) -> None:
        self._emit = emit

    def _log(self, level: str, message: str) -> None:
        if self._emit is not None:
            self._emit(level, message)
        elif level == "info":
            log.info("%s", message)
        else:
            log.debug("%s", message)

    def debug(self, message: str) -> None:
        self._log("debug", message)

    def warning(self, message: str, *, once: bool = False, only_once: bool = False) -> None:
        self._log("info", message)

    info = error = stdout = stderr = debug


class _YoutubeDL(yt_dlp.YoutubeDL):
    """A YoutubeDL that closes every response it opened when it closes. A download cancelled
    from a progress hook leaves its response (and socket) open otherwise."""

    def __init__(self, params: _YoutubeDLOptions) -> None:
        super().__init__(params)
        self._responses = weakref.WeakSet[Response]()

    # (yt-dlp's own Request at run time; the stubs say urllib's)
    def urlopen(self, req: urllib.request.Request | str) -> Response:
        response = super().urlopen(req)
        self._responses.add(response)
        return response

    def close(self) -> None:
        for response in list(self._responses):
            response.close()
        super().close()


@functools.cache
def _site_extractors() -> list[type[InfoExtractor]]:
    """yt-dlp's extractors, except the generic one (it "handles" every URL)."""
    return [ie for ie in gen_extractor_classes() if ie.ie_key() != "Generic"]


def outtmpl(template: str | None) -> str:
    """A udl filename template (e.g. "{title}.{ext}") as a yt-dlp output template."""
    if template is None:
        return _DEFAULT_OUTTMPL
    return "".join(
        text.replace("%", "%%") + (f"%({field})s" if field else "")
        for text, field in template_parts(template)
    )


def _error(e: YtDlpDownloadError) -> DownloadError:
    cause = e.exc_info[1] if e.exc_info else None
    if isinstance(cause, HTTPError):
        retry_after = cause.response.headers.get("Retry-After")
        cause.close()  # yt-dlp leaves the response (and its socket) open
        return ytdlp_error(str(e), status=cause.status, retry_after=retry_after)
    return ytdlp_error(str(e))


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and value >= 0 else None


def progress_from_status(status: Mapping[str, Any]) -> DownloadProgress | None:
    """What a yt-dlp progress hook was given, as progress (None when it is not progress)."""
    if status.get("status") not in ("downloading", "finished"):
        return None
    total = status.get("total_bytes") or status.get("total_bytes_estimate")
    filename = status.get("filename")
    return DownloadProgress(
        downloaded_bytes=int(_number(status.get("downloaded_bytes")) or 0),
        total_bytes=int(total) if (total := _number(total)) is not None else None,
        speed=_number(status.get("speed")),
        eta=_number(status.get("eta")),
        file=Path(filename) if isinstance(filename, str) else None,
    )


def _http_url(*urls: str | None) -> str | None:
    return next((url for url in urls if url and url.startswith(("http://", "https://"))), None)


# yt-dlp's download protocols that are not plain files.
_KINDS: Final[dict[str, MediaKind]] = {
    "m3u8": MediaKind.HLS,
    "m3u8_native": MediaKind.HLS,
    "http_dash_segments": MediaKind.DASH,
}


def _entries(info: _Info) -> list[_Info]:
    """The videos in a result: a playlist's entries, or the result itself."""
    if "entries" not in info:
        return [info]
    return [video for entry in info["entries"] if entry for video in _entries(entry)]


class YtDlpDownloader(Downloader[YtDlpOptions]):
    """yt-dlp: video sites (its 1,800 extractors), plus direct media files and HTML5 <video>
    tags through its generic extractor."""

    name = "yt-dlp"
    options_model = YtDlpOptions
    requires: ClassVar[tuple[Requirement, ...]] = (
        Requirement.module("yt_dlp", hint="Install yt-dlp: `uv add yt-dlp`."),
    )

    def match(self, url: str) -> MatchResult | None:
        for extractor in _site_extractors():
            if extractor.suitable(url):
                return MatchResult(confidence=_SITE_EXTRACTOR, detail=extractor.ie_key())
        return None

    async def _probe(self, ctx: ProbeContext) -> ProbeResult:
        request = self._request("probe", ctx)
        result = await run_worker("yt-dlp", request, cancel=ctx.cancel, logger=log)
        info = cast(_Info, result)
        media = [
            MediaCandidate(
                url=_http_url(video.get("url"), video.get("webpage_url")) or ctx.url,
                kind=_KINDS.get(video.get("protocol", ""), MediaKind.FILE),
                size_bytes=video.get("filesize") or video.get("filesize_approx"),
                title=video.get("title"),
                found_by="yt-dlp",
            )
            for video in _entries(info)
        ]
        return ProbeResult(
            tool=self.name,
            ok=True,
            confidence=_SITE_EXTRACTOR if self.match(ctx.url) else _GENERIC_EXTRACTOR,
            title=info.get("title"),
            media=media,
        )

    async def _download(self, ctx: DownloadContext) -> DownloadResult:
        request = self._request("download", ctx)
        result = await run_worker(
            "yt-dlp", request, cancel=ctx.cancel, on_progress=ctx.progress, logger=log
        )
        info = cast(_Info, result)
        files = [
            Path(download["filepath"])
            for video in _entries(info)
            for download in video.get("requested_downloads", [])
            if "filepath" in download
        ]
        return DownloadResult(tool=self.name, url=ctx.url, files=files, title=info.get("title"))

    def _request(
        self, action: Literal["probe", "download"], ctx: ProbeContext
    ) -> dict[str, JsonValue]:
        payload: dict[str, JsonValue] = {
            "action": action,
            "url": str(ctx.url),
            "headers": dict(ctx.headers),
            "cookies": [_cookie_payload(cookie) for cookie in ctx.cookies],
            "options": cast(dict[str, JsonValue], self.options.model_dump(mode="json")),
        }
        if isinstance(ctx, DownloadContext):
            payload["output_dir"] = str(ctx.output_dir)
            payload["filename_template"] = ctx.filename_template
        return payload

    def extract(
        self,
        ctx: ProbeContext,
        report: ProgressSink | None,
        emit_log: Callable[[str, str], None] | None = None,
    ) -> _Info:
        """Run yt-dlp (in the worker process). It downloads when `report` is given."""
        params = self._params(ctx, report, emit_log)
        try:
            with _YoutubeDL(params) as ydl:
                for cookie in ctx.cookies:
                    ydl.cookiejar.set_cookie(cookie.to_http_cookie())
                info = ydl.extract_info(ctx.url, download=report is not None)
        except DownloadCancelled as e:
            raise Cancelled("The download was cancelled") from e
        except YtDlpDownloadError as e:
            ctx.cancel.check()
            raise _error(e) from e
        return cast(_Info, info)

    def _params(
        self,
        ctx: ProbeContext,
        report: ProgressSink | None,
        emit_log: Callable[[str, str], None] | None = None,
    ) -> _YoutubeDLOptions:
        options = self.options
        params: _YoutubeDLOptions = {
            "logger": YtDlpLogger(emit=emit_log),
            "quiet": True,
            "noprogress": True,
            "color": {"stdout": "never", "stderr": "never"},
            "cachedir": False,  # pyright: ignore[reportAssignmentType] - False turns the cache off
            "noplaylist": options.noplaylist,
            "retries": options.retries,
            "socket_timeout": options.socket_timeout,
        }
        if ctx.headers:
            params["http_headers"] = dict(ctx.headers)
        if options.format:
            params["format"] = options.format
        if isinstance(ctx, DownloadContext) and report is not None:
            output_dir = str(ctx.output_dir)
            params["paths"] = {"home": output_dir, "temp": output_dir}
            params["outtmpl"] = {"default": outtmpl(ctx.filename_template)}
            params["progress_hooks"] = [_hook(report, ctx.cancel)]
        else:
            params["extract_flat"] = "in_playlist"  # a probe lists a playlist's videos only
        params.update(cast("_YoutubeDLOptions", options.params))
        return params


def _hook(report: ProgressSink, cancel: CancelToken) -> Callable[[Mapping[str, Any]], None]:
    """A progress hook: reports progress, and stops the download once `cancel` is cancelled."""

    def hook(status: Mapping[str, Any]) -> None:
        if cancel.cancelled:
            raise DownloadCancelled()
        # yt-dlp only reports "downloading" and "finished", which are both progress.
        if progress := progress_from_status(status):  # pragma: no branch
            report(progress)

    return hook


def _cookie_payload(cookie: Cookie) -> dict[str, JsonValue]:
    """A cookie as JSON for the worker (the value goes over stdin, never argv or a log)."""
    return {
        "name": cookie.name,
        "value": cookie.value.get_secret_value(),
        "domain": cookie.domain,
        "path": cookie.path,
        "secure": cookie.secure,
        "http_only": cookie.http_only,
        "expires": cookie.expires.isoformat() if cookie.expires is not None else None,
    }


class _WorkerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["probe", "download"]
    url: HttpURL
    headers: dict[str, str] = Field(default_factory=dict[str, str])
    cookies: list[Cookie] = Field(default_factory=list[Cookie])
    options: YtDlpOptions
    output_dir: Path | None = None
    filename_template: FilenameTemplate | None = None


def _trim_info(info: _Info) -> dict[str, JsonValue]:
    """Only the fields udl reads: a worker's answer cannot grow without bound."""
    trimmed: dict[str, JsonValue] = {}
    for key in (
        "id",
        "title",
        "ext",
        "url",
        "webpage_url",
        "protocol",
        "filesize",
        "filesize_approx",
    ):
        if key in info:
            trimmed[key] = cast(JsonValue, info[key])  # pyright: ignore[reportTypedDictNotRequiredAccess]
    if "entries" in info:
        trimmed["entries"] = [
            None if entry is None else _trim_info(entry) for entry in info["entries"]
        ]
    if "requested_downloads" in info:
        downloads: list[JsonValue] = []
        for download in info["requested_downloads"]:
            if "filepath" in download:
                downloads.append({"filepath": download["filepath"]})
        trimmed["requested_downloads"] = downloads
    return trimmed


def run_worker_request(
    payload: Mapping[str, JsonValue],
    *,
    emit_progress: Callable[[DownloadProgress], None],
    emit_log: Callable[[str, str], None],
) -> dict[str, JsonValue]:
    """What the worker does for yt-dlp: one probe or download, returning the trimmed info."""
    request = _WorkerRequest.model_validate(payload)
    downloader = YtDlpDownloader(request.options)
    if request.action == "download":
        if request.output_dir is None:
            raise DownloadError("the worker request has no output directory", tool="yt-dlp")
        ctx: ProbeContext = DownloadContext(
            url=request.url,
            headers=request.headers,
            cookies=request.cookies,
            output_dir=request.output_dir,
            filename_template=request.filename_template,
            progress=emit_progress,
        )
        report: ProgressSink | None = emit_progress
    else:
        ctx = ProbeContext(url=request.url, headers=request.headers, cookies=request.cookies)
        report = None
    return _trim_info(downloader.extract(ctx, report, emit_log))
