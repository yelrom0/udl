import pytest

from udl.errors import NotAllowed
from udl.hosts.images import parse_containerfile
from udl.plugins.apps.orch.models import Guard

D = "python@sha256:" + "a" * 64
BAD = {
    "continued": f"FROM {D}\nRUN \\\n  --mount=type=cache,target=/x true\n",
    "tab": f"FROM {D}\nRUN\t--mount=type=cache,target=/x true\n",
    "quoted": (
        f'FROM {D}\nRUN --mount="type=cache",target=/x --mount=target=/y,type="secret" true\n'
    ),
    "variable": f"FROM {D}\nARG T=cache\nRUN --mount=type=${{T}},target=/x true\n",
    "syntax-nospace": f"#syntax=evil/frontend\nFROM {D}\n",
    "syntax-spaces": f"# syntax = evil/frontend\nFROM {D}\n",
    "syntax-slashes": f"//syntax=evil/frontend\nFROM {D}\n",
    "escape": f"# escape=`\nFROM {D}\nRUN `\n --mount=type=ssh true\n",
    "onbuild": f"FROM {D}\nONBUILD RUN --mount=type=secret,id=x true\n",
    "from-tab": f"FROM {D}\nFROM\tevil:latest\n",
}


@pytest.mark.parametrize("name", list(BAD))
def test_refused(name: str) -> None:
    with pytest.raises(NotAllowed):
        parse_containerfile(BAD[name])


GOOD = {
    "stage": f"FROM {D} AS build\nRUN true\nFROM build AS runtime\nCOPY --from=build /a /b\n",
    "uv": f"FROM {D} AS uv\nFROM {D}\nCOPY --from=uv /uv /usr/local/bin/uv\n",
}


@pytest.mark.parametrize("name", list(GOOD))
def test_needed_for_our_own(name: str) -> None:
    parse_containerfile(GOOD[name])


def test_what_a_run_stores_can_be_read_again() -> None:
    guard = Guard(command=["true"], run_in="container", containerfile="ci/Containerfile")
    stored = guard.model_copy(update={"image": "udl-built-x-y", "image_tag": None})
    Guard.model_validate(stored.model_dump())
