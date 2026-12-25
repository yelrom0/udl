"""Temporary folders for jobs (63.9): local and remote branches, markers and expiry."""

# System Imports
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

# Package Imports
import pytest

# Local Imports
from support.remote_shell import LocalAsRemoteShell
from udl.errors import NotAllowed
from udl.hosts.shell import Host, HostTransport
from udl.plugins.apps.orch import job_tmp


def remote_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalAsRemoteShell:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    host = Host(name="remote", transport=HostTransport.SSH, ssh="remote", work_dir=str(tmp_path))
    return LocalAsRemoteShell(host)


def test_remote_root_and_markers_are_read_through_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    async def go() -> None:
        shell = remote_shell(tmp_path, monkeypatch)
        root = await job_tmp.root_for(shell)
        assert root == str(tmp_path / "cache" / "udl" / "jobs")
        job = uuid4()
        path = await job_tmp.create(
            shell,
            job_id=job,
            project="udl",
            task="F-1.1",
            now=datetime.now(UTC),
            same_task_cleanup=False,
        )
        assert path == f"{root}/{job.hex[:8]}"
        markers = await job_tmp._remote_markers(shell, root)  # pyright: ignore[reportPrivateUsage]
        assert len(markers) == 1
        assert markers[0][0] == path
        assert markers[0][1]["job"] == str(job)

    asyncio.run(go())


def test_remote_create_refuses_symlinks_and_someone_elses_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    async def go() -> None:
        shell = remote_shell(tmp_path, monkeypatch)
        root = Path(await job_tmp.root_for(shell))
        root.mkdir(parents=True)  # noqa: ASYNC240
        now = datetime.now(UTC)

        target = tmp_path / "target"
        target.mkdir()
        link_job = uuid4()
        link = root / link_job.hex[:8]
        link.symlink_to(target, target_is_directory=True)
        with pytest.raises(NotAllowed, match="symbolic link"):
            await job_tmp.create(
                shell,
                job_id=link_job,
                project="udl",
                task="F-1.1",
                now=now,
                same_task_cleanup=False,
            )
        assert link.is_symlink()

        other_job = uuid4()
        other = root / other_job.hex[:8]
        other.mkdir()
        (other / ".job.json").write_text("job=00000000-0000-0000-0000-000000000000\n")
        with pytest.raises(NotAllowed, match="could not make"):
            await job_tmp.create(
                shell,
                job_id=other_job,
                project="udl",
                task="F-1.1",
                now=now,
                same_task_cleanup=False,
            )
        assert other.exists()

        job = uuid4()
        again = await job_tmp.create(
            shell,
            job_id=job,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
        replaced = await job_tmp.create(
            shell,
            job_id=job,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
        assert again == replaced

    asyncio.run(go())


def test_remote_remove_checks_the_marker_and_the_job_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    async def go() -> None:
        shell = remote_shell(tmp_path, monkeypatch)
        now = datetime.now(UTC)
        job = uuid4()
        path = await job_tmp.create(
            shell,
            job_id=job,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
        assert not await job_tmp.remove(shell, path, uuid4())
        assert Path(path).exists()  # noqa: ASYNC240
        assert await job_tmp.remove(shell, path, job)
        assert not Path(path).exists()  # noqa: ASYNC240

        stray = Path(await job_tmp.root_for(shell)) / "stray"
        stray.mkdir(parents=True)
        assert not await job_tmp.remove(shell, str(stray))
        assert stray.exists()

        target = tmp_path / "target"
        target.mkdir()
        link = Path(await job_tmp.root_for(shell)) / uuid4().hex[:8]
        link.symlink_to(target, target_is_directory=True)
        assert not await job_tmp.remove(shell, str(link))
        assert link.is_symlink()

    asyncio.run(go())


def test_remote_clean_keeps_unknown_same_task_and_removes_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    async def go() -> None:
        shell = remote_shell(tmp_path, monkeypatch)
        now = datetime.now(UTC)
        inline_id = uuid4()
        inline = await job_tmp.create(
            shell,
            job_id=inline_id,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
        queued_id = uuid4()
        queued = await job_tmp.create(
            shell,
            job_id=queued_id,
            project="udl",
            task="F-1.1",
            now=now,
            keep_job_ids={queued_id},
            known_job_ids={queued_id},
            same_task_cleanup=True,
        )
        assert Path(inline).exists()  # noqa: ASYNC240
        assert Path(queued).exists()  # noqa: ASYNC240

        old_id = uuid4()
        old = await job_tmp.create(
            shell,
            job_id=old_id,
            project="udl",
            task="F-1.1",
            now=now - timedelta(days=2),
            same_task_cleanup=False,
        )
        await job_tmp.clean_task(
            shell,
            now=now,
            project="udl",
            task="F-1.1",
            keep_job_ids={queued_id},
            known_job_ids={queued_id},
        )
        assert Path(inline).exists()  # noqa: ASYNC240
        assert Path(queued).exists()  # noqa: ASYNC240
        assert not Path(old).exists()  # noqa: ASYNC240

    asyncio.run(go())


def test_local_clean_removes_expired_and_known_ended_same_task_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from udl.hosts.shell import LocalShell

    async def go() -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        shell = LocalShell(Host.local(str(tmp_path)))
        now = datetime.now(UTC)
        inline_id = uuid4()
        inline = await job_tmp.create(
            shell,
            job_id=inline_id,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
        ended_id = uuid4()
        ended = await job_tmp.create(
            shell,
            job_id=ended_id,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
        kept_id = uuid4()
        kept = await job_tmp.create(
            shell,
            job_id=kept_id,
            project="udl",
            task="F-1.1",
            now=now,
            same_task_cleanup=False,
        )
        old_id = uuid4()
        old = await job_tmp.create(
            shell,
            job_id=old_id,
            project="udl",
            task="F-1.1",
            now=now - timedelta(days=2),
            same_task_cleanup=False,
        )
        await job_tmp.clean_task(
            shell,
            now=now,
            project="udl",
            task="F-1.1",
            keep_job_ids={kept_id},
            known_job_ids={ended_id, kept_id},
        )
        assert Path(inline).exists()  # noqa: ASYNC240
        assert not Path(ended).exists()  # noqa: ASYNC240
        assert Path(kept).exists()  # noqa: ASYNC240
        assert not Path(old).exists()  # noqa: ASYNC240

    asyncio.run(go())


def test_malformed_markers_and_unknown_ages_are_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from udl.hosts.shell import LocalShell

    async def go() -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        shell = LocalShell(Host.local(str(tmp_path)))
        root = tmp_path / "cache" / "udl" / "jobs"
        root.mkdir(parents=True)
        folders: list[Path] = []
        for name, text in (
            ("bad1", "not a marker"),
            ("bad2", "job=not-a-uuid"),
            ("bad3", f"job={uuid4()}"),
            ("bad4", f"job={uuid4()}\nproject=udl\ntask=F-1.1\ncreated_at=nope\n"),
        ):
            folder = root / name
            folder.mkdir()
            (folder / ".job.json").write_text(text)
            folders.append(folder)
        await job_tmp.clean_task(
            shell,
            now=datetime.now(UTC),
            project="udl",
            task="F-1.1",
            keep_job_ids=set(),
            known_job_ids={UUID(int=0)},
        )
        for folder in folders:
            assert folder.exists()
            assert not await job_tmp.remove(shell, str(folder))
            assert folder.exists()

        old_id = uuid4()
        old = root / old_id.hex[:8]
        old.mkdir()
        (old / ".job.json").write_text(
            f"job={old_id}\nproject=udl\ntask=F-1.1\n"
            f"created_at={(datetime.now(UTC) - timedelta(days=2)).isoformat()}\n"
        )
        await job_tmp.clean_task(
            shell,
            now=datetime.now(UTC),
            project="udl",
            task="F-1.1",
            keep_job_ids=set(),
            known_job_ids=set(),
        )
        assert not old.exists()

    asyncio.run(go())
