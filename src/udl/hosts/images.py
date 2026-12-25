"""Container images for guards (62.6): resolve a tag to a digest, build a Containerfile safely,
keep one build per hash, and clean old images by label."""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from collections.abc import Sequence
from datetime import datetime, timedelta

from udl.errors import NotAllowed
from udl.hosts.container import udl_id
from udl.hosts.shell import HostShell
from udl.process import CancelToken

DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
BUILD_MINUTES = 20
IMAGE_LABEL = "udl-image"


def is_digest(image: str) -> bool:
    return DIGEST_RE.search(image) is not None


async def resolve_image(
    base: HostShell,
    *,
    engine: str,
    image: str,
    within: timedelta | None = None,
    cancel: CancelToken | None = None,
) -> str:
    """A tag looked up once: the image by its digest (`name@sha256:...`). A digest is itself."""
    if is_digest(image):
        return image
    inspected = await base.run([engine, "image", "inspect", image], check=False, cancel=cancel)
    if inspected.returncode != 0:
        pulled = await base.run(
            [engine, "pull", image],
            check=False,
            within=within or timedelta(minutes=10),
            cancel=cancel,
        )
        if pulled.returncode != 0:
            lines = (pulled.stderr or pulled.stdout).strip().splitlines()
            detail = f": {lines[-1]}" if lines else ""
            raise NotAllowed(
                f"The container image {image!r} is not there and could not be pulled{detail}"
            )
    found = await base.run(
        [engine, "image", "inspect", "--format", "{{index .RepoDigests 0}}", image],
        check=False,
        cancel=cancel,
    )
    ref = found.stdout.strip().splitlines()[0] if found.stdout.strip() else ""
    if "@sha256:" in ref:
        return ref
    ident = await base.run(
        [engine, "image", "inspect", "--format", "{{.Id}}", image], check=False, cancel=cancel
    )
    value = ident.stdout.strip()
    if value.startswith("sha256:"):
        return f"{image.split(':', 1)[0]}@{value}"
    raise NotAllowed(f"Could not tell the digest of the container image {image!r}")


@dataclass(frozen=True)
class Containerfile:
    """What a Containerfile asks for, checked: its base digests and copied paths."""

    text: str
    bases: tuple[str, ...]
    sources: tuple[str, ...]
    file_hash: str


def _refuse_sentence(problem: str) -> NotAllowed:
    return NotAllowed(f"the Containerfile is refused: {problem}")


def _tokens(line: str) -> list[str]:
    return line.split()


def parse_containerfile(text: str) -> Containerfile:
    """Read a Containerfile and refuse what a branch's build must not reach."""
    lines = text.splitlines()
    for raw in lines:
        if raw.lstrip().lower().startswith("# syntax="):
            raise _refuse_sentence("# syntax= is not allowed in a guard's Containerfile")
    bases: list[str] = []
    sources: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        upper = line.upper()
        if upper.startswith("FROM "):
            parts = _tokens(line)
            rest = [one for one in parts[1:] if not one.startswith("--")]
            if not rest:
                raise _refuse_sentence("a FROM line needs a base image")
            base = rest[0]
            if not is_digest(base):
                raise _refuse_sentence(f"the base image {base!r} has no digest")
            bases.append(base)
            continue
        if upper.startswith("RUN "):
            lower = line.lower()
            if "--mount=" in lower:
                for kind in ("cache", "secret", "ssh"):
                    if re.search(rf"--mount=\S*type={kind}\b", lower) or f"type={kind}" in lower:
                        raise _refuse_sentence(f"RUN --mount=type={kind} is not allowed")
            if "--network=host" in lower:
                raise _refuse_sentence("--network=host is not allowed")
            if "--security=insecure" in lower:
                raise _refuse_sentence("--security=insecure is not allowed")
            continue
        if upper.startswith(("COPY ", "ADD ")):
            if "--from=" in line:
                raise _refuse_sentence("COPY --from is not allowed")
            parts = _tokens(line)
            args = [one for one in parts[1:] if not one.startswith("--")]
            if len(args) < 2:
                continue
            for src in args[:-1]:
                if src.startswith(("http://", "https://")):
                    raise _refuse_sentence(f"a COPY source outside the repo is not allowed: {src}")
                if src.startswith("/") or ".." in src.split("/"):
                    raise _refuse_sentence(f"a COPY source outside the repo is not allowed: {src}")
                sources.append(src)
    if not bases:
        raise _refuse_sentence("a Containerfile needs a FROM line with a base image by digest")
    file_hash = hashlib.sha256(text.encode()).hexdigest()
    return Containerfile(
        text=text, bases=tuple(bases), sources=tuple(dict.fromkeys(sources)), file_hash=file_hash
    )


def _safe_path(path: str) -> None:
    if path.startswith("/") or ".." in path.split("/") or path in ("", "."):
        raise _refuse_sentence(f"a COPY source outside the repo is not allowed: {path}")


async def _check_source(base: HostShell, copy: str, sha: str, source: str) -> list[str]:
    """Refuse a source outside the repo (also through a symlink); answer the files it names."""
    _safe_path(source)
    found = await base.run(
        ["git", "-C", copy, "ls-tree", "-r", "-z", sha, "--", source], check=False
    )
    if found.returncode != 0:
        raise _refuse_sentence(f"a COPY source could not be read: {source}")
    entries = [one for one in found.stdout.split("\0") if one]
    names: list[str] = []
    for entry in entries:
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) < 3:
            continue
        mode, kind = parts[0], parts[1]
        if kind != "blob":
            continue
        if mode == "120000":
            target = await base.run(["git", "-C", copy, "show", f"{sha}:{path}"], check=False)
            dest = target.stdout.strip()
            if dest.startswith("/") or ".." in dest.split("/"):
                raise _refuse_sentence(f"a COPY source outside the repo is not allowed: {path}")
        names.append(path)
    if not names:
        # (A single file is not listed by ls-tree -r with a path? It is, as a blob.)
        single = await base.run(
            ["git", "-C", copy, "cat-file", "-t", f"{sha}:{source}"], check=False
        )
        if single.returncode != 0 or single.stdout.strip() not in ("blob", "tree"):
            raise _refuse_sentence(f"a COPY source outside the repo is not allowed: {source}")
        if single.stdout.strip() == "blob":
            names = [source]
    return names


def build_hash(parsed: Containerfile, bases: tuple[str, ...], blobs: dict[str, str]) -> str:
    text = (
        parsed.text
        + "\n"
        + "\n".join(bases)
        + "\n"
        + "\n".join(f"{path}:{blobs.get(path, '')}" for path in parsed.sources)
    )
    return hashlib.sha256(text.encode()).hexdigest()


_BUILD_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}


def _build_lock(host: str, key: str) -> asyncio.Lock:
    lock = _BUILD_LOCKS.get((host, key))
    if lock is None:
        lock = asyncio.Lock()
        _BUILD_LOCKS[(host, key)] = lock
    return lock


async def ensure_built_image(
    base: HostShell,
    *,
    engine: str,
    copy: str,
    sha: str,
    containerfile: str,
    tmp_dir: str,
    labels: Sequence[str] = (),
    cancel: CancelToken | None = None,
) -> tuple[str, str]:
    """Build `containerfile` from the job's commit when its hash is new; answer image and log."""
    path = containerfile.strip()
    if path.startswith("/") or ".." in path.split("/"):
        raise _refuse_sentence(f"the Containerfile path is outside the repo: {containerfile}")
    shown = await base.run(["git", "-C", copy, "show", f"{sha}:{path}"], check=False, cancel=cancel)
    if shown.returncode != 0:
        raise NotAllowed(f"The Containerfile {containerfile!r} is not in the job's commit")
    parsed = parse_containerfile(shown.stdout)
    files: list[str] = []
    for source in parsed.sources:
        files.extend(await _check_source(base, copy, sha, source))
    files = list(dict.fromkeys(files))
    blobs: dict[str, str] = {}
    for source in parsed.sources:
        blob = await base.run(
            ["git", "-C", copy, "rev-parse", f"{sha}:{source}"], check=False, cancel=cancel
        )
        blobs[source] = blob.stdout.strip()
    key = build_hash(parsed, parsed.bases, blobs)
    owner = udl_id()
    tag = f"udl-built-{owner[:10]}-{key[:20]}"
    async with _build_lock(base.host.name, key):
        seen = await base.run([engine, "image", "inspect", tag], check=False, cancel=cancel)
        if seen.returncode == 0:
            return tag, ""
        build_dir = f"{tmp_dir}/build-{key[:16]}"
        script = (
            'set -eu; b=$1; c=$2; s=$3; shift 3; rm -rf -- "$b"; mkdir -p -- "$b"; '
            'if [ "$#" -gt 0 ]; then git -c core.hooksPath=/dev/null -C "$c" archive "$s" -- "$@" | tar -x -C "$b"; fi'
        )
        made = await base.run(
            ["sh", "-c", script, "sh", build_dir, copy, sha, *files],
            check=False,
            cancel=cancel,
        )
        if made.returncode != 0:
            raise NotAllowed("Could not make the folder for the image build")
        wrote = await base.run(
            ["sh", "-c", 'cat > "$1/Containerfile"', "sh", build_dir],
            stdin=parsed.text.encode(),
            check=False,
            cancel=cancel,
        )
        if wrote.returncode != 0:
            raise NotAllowed("Could not write the Containerfile for the image build")
        all_labels = [*labels, f"udl-owner={owner}", f"{IMAGE_LABEL}={key}"]
        argv = [engine, "build", "--tag", tag, "--file", f"{build_dir}/Containerfile"]
        for label in all_labels:
            argv += ["--label", label]
        argv.append(build_dir)
        built = await base.run(
            argv,
            within=timedelta(minutes=BUILD_MINUTES),
            check=False,
            cancel=cancel,
            tail=True,
        )
        await base.run(["sh", "-c", 'rm -rf -- "$1"', "sh", build_dir], check=False)
        log_text = (built.stdout or "") + (built.stderr or "")
        if built.returncode != 0:
            lines = log_text.strip().splitlines()
            raise NotAllowed(
                "the Containerfile build failed",
                hint="\n".join(lines[-10:]) or None,
            )
        return tag, log_text


async def cleanup_old_images(
    base: HostShell,
    *,
    engine: str,
    owner_id: str | None = None,
    now: datetime | None = None,
    days: int = 14,
) -> list[str]:
    """Remove images this udl built that no guard has used for `days`, by our labels only."""
    owner = owner_id or udl_id()
    listed = await base.run(
        [
            engine,
            "images",
            "--filter",
            f"label=udl-owner={owner}",
            "--filter",
            f"label={IMAGE_LABEL}",
            "--format",
            "{{.ID}}|{{.CreatedAt}}",
        ],
        check=False,
    )
    cutoff = (now or datetime.now().astimezone()) - timedelta(days=days)
    removed: list[str] = []
    for line in listed.stdout.splitlines():
        ident, _, created = line.strip().partition("|")
        if not ident or not created:
            continue
        try:
            when = datetime.fromisoformat(created.replace(" ", "T").split(".")[0]).astimezone()
        except ValueError:
            continue
        if when > cutoff:
            continue
        await base.run([engine, "rmi", ident], check=False)
        removed.append(ident)
    return removed
