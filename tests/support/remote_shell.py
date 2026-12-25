"""A host that says it is reached over SSH, whose commands run on this machine.

The remote branches of `udl.plugins.apps.orch.job_tmp` build shell scripts and pass them to
the host's shell. This shell runs them locally, so the scripts are exercised as real shell code
without an SSH server. It is only for tests that need a non-local `Host`."""

# Local Imports
from udl.hosts.shell import Host, HostTransport, LocalShell, Probe


class LocalAsRemoteShell(LocalShell):
    """Runs argv locally, but its host's transport is SSH (so the remote branches run)."""

    def __init__(self, host: Host | None = None) -> None:
        self.host = host or Host(
            name="remote", transport=HostTransport.SSH, ssh="remote", work_dir="/w"
        )
        self.probe = Probe(self)
        self._groups = {}
