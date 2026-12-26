"""Container images for guards (62.6): resolve a tag to a digest, build a Containerfile safely,
keep one build per hash, and clean old images by label."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from udl.errors import NotAllowed
from udl.hosts.container import udl_id
from udl.hosts.shell import HostShell, ResourceLimits
from udl.process import CancelToken, ProcessResult


class ImageShell(Protocol):
    """The part of HostShell the image lookups need: run a program and read its result."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        cancel: CancelToken | None = None,
        check: bool = True,
        tail: bool = False,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> Awaitable[ProcessResult]: ...


DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
BUILD_MINUTES = 20
IMAGE_LABEL = "udl-image"


def is_digest(image: str) -> bool:
    return DIGEST_RE.search(image) is not None


def image_repo(image: str) -> str:
    """The repository part of an image reference (no tag or digest; keeps a registry port)."""
    name = image.split("@", 1)[0]
    last_slash = name.rfind("/")
    last_colon = name.rfind(":")
    if last_colon > last_slash:
        name = name[:last_colon]
    return name


async def resolve_image(
    base: ImageShell,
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
        return value
    raise NotAllowed(f"Could not tell the digest of the container image {image!r}")


async def inspect_tag_digest(
    base: ImageShell,
    *,
    engine: str,
    tag: str,
    cancel: CancelToken | None = None,
) -> tuple[str | None, str | None]:
    """Ask the registry what a tag points at now, without pulling: (digest, problem)."""
    if engine.endswith("podman"):
        done = await base.run([engine, "manifest", "inspect", tag], check=False, cancel=cancel)
        if done.returncode != 0:
            lines = (done.stderr or done.stdout).strip().splitlines()
            return None, lines[-1] if lines else "could not reach the registry"
        found = re.search(r'"Digest"\s*:\s*"(sha256:[0-9a-f]{64})"', done.stdout)
        if found is None:
            return None, "the registry did not give a digest"
        return f"{image_repo(tag)}@{found.group(1)}", None
    done = await base.run(
        [engine, "buildx", "imagetools", "inspect", tag, "--format", "{{.Manifest.Digest}}"],
        check=False,
        cancel=cancel,
    )
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        return None, lines[-1] if lines else "could not reach the registry"
    value = done.stdout.strip().splitlines()[-1].strip() if done.stdout.strip() else ""
    if not value.startswith("sha256:"):
        return None, "the registry did not give a digest"
    return f"{image_repo(tag)}@{value}", None


@dataclass(frozen=True)
class Containerfile:
    """What a Containerfile asks for, checked: its base digests and copied paths."""

    text: str
    bases: tuple[str, ...]
    sources: tuple[str, ...]
    file_hash: str


_ALLOWED_INSTRUCTIONS = {
    "FROM",
    "RUN",
    "COPY",
    "ADD",
    "ENV",
    "ARG",
    "WORKDIR",
    "USER",
    "LABEL",
    "SHELL",
    "EXPOSE",
    "CMD",
    "ENTRYPOINT",
    "STOPSIGNAL",
    "HEALTHCHECK",
    "VOLUME",
}


def _refuse_sentence(problem: str) -> NotAllowed:
    return NotAllowed(f"the Containerfile is refused: {problem}")


def _is_directive(raw: str) -> str | None:
    stripped = raw.strip()
    if stripped.startswith("#") or stripped.startswith("//"):
        body = stripped.lstrip("#/").strip()
        lower = body.lower()
        for word in ("syntax", "escape", "check"):
            if lower.startswith(word) and "=" in body:
                return word
    return None


def parse_containerfile(text: str) -> Containerfile:
    """Read a Containerfile and refuse what a branch's build must not reach.

    An allow-list of instructions, not a list of forbidden things: continued lines are joined
    first, every spelling of the parser directives is refused, and RUN takes no options."""
    raw_lines = text.splitlines()
    for raw in raw_lines:
        directive = _is_directive(raw)
        if directive is not None:
            raise _refuse_sentence(
                f"{directive} directives are not allowed in a guard's Containerfile"
            )
    first = next(
        (
            line.strip()
            for line in raw_lines
            if line.strip() and not line.strip().startswith(("#", "//"))
        ),
        "",
    )
    if first.startswith("["):
        raise _refuse_sentence("a JSON first line is not allowed in a guard's Containerfile")
    joined: list[str] = []
    current = ""
    for raw in raw_lines:
        line = raw.rstrip()
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        current += line
        joined.append(current)
        current = ""
    if current:
        joined.append(current)
    bases: list[str] = []
    sources: list[str] = []
    stages: set[str] = set()
    saw_from = False
    for raw in joined:
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        if "<<" in line:
            raise _refuse_sentence("heredocs are not allowed in a guard's Containerfile")
        parts = line.split()
        if not parts:
            continue
        instruction = parts[0].upper()
        if instruction not in _ALLOWED_INSTRUCTIONS:
            raise _refuse_sentence(f"{parts[0]} is not allowed in a guard's Containerfile")
        args = parts[1:]
        if instruction == "FROM":
            saw_from = True
            rest = [one for one in args if not one.startswith("--")]
            if not rest:
                raise _refuse_sentence("a FROM line needs a base image")
            base = rest[0]
            lowered = base.lower()
            if lowered == "scratch" or lowered in stages:
                pass
            elif is_digest(base):
                bases.append(base)
            else:
                raise _refuse_sentence(f"the base image {base!r} has no digest")
            if "AS" in [one.upper() for one in rest]:
                at = [one.upper() for one in rest].index("AS")
                if at + 1 < len(rest):
                    stages.add(rest[at + 1].lower())
            continue
        if instruction == "RUN":
            if args and args[0].startswith("-"):
                raise _refuse_sentence("RUN takes no --… options in a guard's Containerfile")
            continue
        if instruction in ("COPY", "ADD"):
            flags: list[str] = []
            while args and args[0].startswith("--"):
                flags.append(args.pop(0))
            from_value: str | None = None
            for flag in flags:
                name, _, value = flag.partition("=")
                if name in ("--chown", "--chmod"):
                    continue
                if name == "--link":
                    continue
                if name == "--from":
                    from_value = value
                    if value.lower() in stages or is_digest(value):
                        continue
                    raise _refuse_sentence(
                        "COPY --from an image is allowed only by digest, or from an earlier stage"
                    )
                raise _refuse_sentence(f"{name} is not allowed on {instruction}")
            if len(args) < 2:
                raise _refuse_sentence(f"{instruction} needs a source and a destination")
            if from_value is not None:
                continue
            for src in args[:-1]:
                if src in (".", "./") or any(ch in src for ch in "*?["):
                    raise _refuse_sentence(
                        f"name the files to copy instead of {src!r} in a guard's Containerfile"
                    )
                if src.startswith(("http://", "https://")):
                    raise _refuse_sentence(
                        f"a {instruction} source outside the repo is not allowed: {src}"
                    )
                if src.startswith("/") or ".." in src.split("/"):
                    raise _refuse_sentence(
                        f"a {instruction} source outside the repo is not allowed: {src}"
                    )
                sources.append(src)
            continue
    if not saw_from:
        raise _refuse_sentence("a Containerfile needs a FROM line with a base image by digest")
    file_hash = hashlib.sha256(text.encode()).hexdigest()
    return Containerfile(
        text=text,
        bases=tuple(dict.fromkeys(bases)),
        sources=tuple(dict.fromkeys(sources)),
        file_hash=file_hash,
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
        single = await base.run(
            ["git", "-C", copy, "cat-file", "-t", f"{sha}:{source}"], check=False
        )
        if single.returncode != 0 or single.stdout.strip() not in ("blob", "tree"):
            raise _refuse_sentence(f"a COPY source outside the repo is not allowed: {source}")
        if single.stdout.strip() == "blob":
            names = [source]
    return names


def build_hash(
    parsed: Containerfile,
    bases: tuple[str, ...],
    blobs: dict[str, str],
    network: str = "open",
) -> str:
    text = (
        parsed.text
        + "\n"
        + "\n".join(bases)
        + "\n"
        + "\n".join(f"{path}:{blobs.get(path, '')}" for path in parsed.sources)
        + f"\nnetwork:{network}"
    )
    return hashlib.sha256(text.encode()).hexdigest()


_BUILD_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
_BUILD_MEMORY_FLAGS: dict[tuple[str, str], str | None] = {}


def _build_lock(host: str, key: str) -> asyncio.Lock:
    lock = _BUILD_LOCKS.get((host, key))
    if lock is None:
        lock = asyncio.Lock()
        _BUILD_LOCKS[(host, key)] = lock
    return lock


async def _build_memory_flag(base: HostShell, engine: str) -> str | None:
    """How this host's builder takes a memory limit for a build, or None when it cannot."""
    key = (base.host.name, engine)
    if key in _BUILD_MEMORY_FLAGS:
        return _BUILD_MEMORY_FLAGS[key]
    if engine.endswith("podman"):
        flag: str | None = "--memory"
    else:
        helped = await base.run([engine, "build", "--help"], check=False)
        text = (helped.stdout or "") + (helped.stderr or "")
        flag = "--resource" if helped.returncode == 0 and "--resource" in text else None
    _BUILD_MEMORY_FLAGS[key] = flag
    return flag


async def ensure_built_image(
    base: HostShell,
    *,
    engine: str,
    copy: str,
    sha: str,
    containerfile: str,
    tmp_dir: str,
    labels: Sequence[str] = (),
    network: str = "open",
    memory: int | None = None,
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
    closed = network == "none"
    key = build_hash(parsed, parsed.bases, blobs, "none" if closed else "open")
    owner = udl_id()
    tag = f"udl-built-{owner[:10]}-{key[:20]}"
    async with _build_lock(base.host.name, key):
        seen = await base.run([engine, "image", "inspect", tag], check=False, cancel=cancel)
        if seen.returncode == 0:
            return tag, ""
        build_dir = f"{tmp_dir}/build-{key[:16]}"
        script = (
            'set -eu; b=$1; c=$2; s=$3; shift 3; rm -rf -- "$b"; mkdir -p -- "$b"; '
            'if [ "$#" -gt 0 ]; then '
            'git -c core.hooksPath=/dev/null -C "$c" archive "$s" -- "$@" | tar -x -C "$b"; fi'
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
        if closed:
            argv.append("--network=none")
        memory_flag: str | None = None
        if memory is not None:
            memory_flag = await _build_memory_flag(base, engine)
            if memory_flag == "--resource":
                argv += ["--resource", f"memory={memory}"]
            elif memory_flag == "--memory":
                argv += ["--memory", str(memory)]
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
        if memory is not None and memory_flag is None:
            note = (
                "this builder cannot limit the build's memory; the build ran without a memory limit"
            )
            log_text = f"{log_text.rstrip()}\n{note}\n" if log_text.strip() else f"{note}\n"
        if built.returncode != 0:
            hint_text = log_text.strip()
            if closed:
                note = "This guard has no network, so its image is built without one too."
                hint_text = f"{hint_text}\n{note}" if hint_text else note
            raise NotAllowed(
                "the Containerfile build failed",
                hint=hint_text or None,
            )
        return tag, log_text


def _parse_created(value: str) -> datetime | None:
    """An image's creation time from `image inspect --format {{.Created}}`: Docker's RFC 3339,
    or Podman's `YYYY-MM-DD HH:MM:SS.fffffffff +0000 UTC`."""
    text = value.strip()
    if not text:
        return None
    parts = text.split()
    if len(parts) == 4 and parts[2].startswith(("+", "-")) and parts[3].isalpha():
        text = f"{parts[0]}T{parts[1]}{parts[2]}"
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


async def cleanup_old_images(
    base: HostShell,
    *,
    engine: str,
    owner_id: str | None = None,
    now: datetime | None = None,
    days: int = 14,
    last_used: Mapping[str, datetime] | None = None,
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
            "{{.ID}}|{{.Repository}}:{{.Tag}}",
        ],
        check=False,
    )
    cutoff = (now or datetime.now().astimezone()) - timedelta(days=days)
    removed: list[str] = []
    for line in listed.stdout.splitlines():
        ident, _, rest = line.strip().partition("|")
        ref = rest.partition("|")[0]
        if not ident:
            continue
        used: datetime | None = None
        if last_used is not None:
            for key in (ident, ref):
                candidate = last_used.get(key)
                if candidate is not None and (used is None or candidate > used):
                    used = candidate
        if used is not None:
            when = used
        else:
            inspected = await base.run(
                [engine, "image", "inspect", "--format", "{{.Created}}", ident], check=False
            )
            if inspected.returncode != 0:
                continue
            parsed = _parse_created(inspected.stdout)
            if parsed is None:
                continue
            when = parsed
        if when > cutoff:
            continue
        said = await base.run([engine, "rmi", ident], check=False)
        if said.returncode != 0:
            continue
        removed.append(ident)
    return removed
