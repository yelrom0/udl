"""
---------------
- resources.py -
---------------

The names of the resources the orchestrator's records and notices hang on (45.30): a project,
a feature, a task (its feature and key), an agent or a host. One place for their spelling, used
by the plugin's operations and filters, its reports and its change notices.
"""

# Local Imports
from udl.people.policy import WORKSPACE

__all__ = ["WORKSPACE", "agent", "feature", "host", "project", "sign_in", "task"]


def project(name: str) -> str:
    """The resource of a project."""
    return f"project:{name}"


def feature(project: str, key: str) -> str:
    """The resource of a feature in `project`."""
    return f"feature:{project}/{key}"


def task(project: str, feature: str, key: str) -> str:
    """The resource of a task in a feature of `project`."""
    return f"feature:{project}/{feature}/{key}"


def agent(name: str) -> str:
    """The resource of an agent."""
    return f"agent:{name}"


def host(name: str) -> str:
    """The resource of a host."""
    return f"host:{name}"


def sign_in(host: str, runner: str, name: str) -> str:
    """The resource of a harness sign-in on a host."""
    return f"sign_in:{host}/{runner}/{name}"
