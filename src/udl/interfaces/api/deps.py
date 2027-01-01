"""
-----------
- deps.py -
-----------

What the routes share: the app's service, and the docs each route takes from its operation
"""

# System Imports
from collections.abc import Mapping
from typing import Annotated, Any

# Package Imports
from fastapi import Depends, Request
from pydantic import BaseModel

# Local Imports
from udl.core.operations import Operation, asked_workspace, current_workspace, operations
from udl.core.service import UDLService
from udl.errors import ErrorInfo
from udl.hub.config import not_a_hub
from udl.hub.operations import HubOperations
from udl.hub.records import workspace_not_found
from udl.people.principals import PrincipalKind, current_principal


async def service(request: Request) -> UDLService:
    """The app's service (its lifespan starts and closes it), or on a hub the service of the
    workspace the request asks for."""
    workspaces = request.app.state.workspace_services
    name = current_workspace.get() or "default"
    if workspaces is None:
        if name != "default":
            raise not_a_hub(name)
        return request.app.state.service
    who = current_principal.get()
    if (
        who is not None
        and who.kind is PrincipalKind.USER
        and not who.is_hub_admin
        and who.role is None
    ):
        raise workspace_not_found(asked_workspace.get() or name)
    return await workspaces.get(name)


ServiceDep = Annotated[UDLService, Depends(service)]


async def call_as[T: BaseModel](
    service: UDLService,
    name: str,
    request: BaseModel | Mapping[str, Any],
    model: type[T],
) -> T:
    """Run the operation `name` through `service.call` and give its answer as `model`."""
    answer = await service.call(name, request)
    if not isinstance(answer, model):
        raise TypeError(
            f"The {name} operation answered a {type(answer).__name__}, not {model.__name__}"
        )
    return answer


async def hub_service(request: Request) -> HubOperations:
    """The hub's workspace operations, on the app's started workspace services."""
    workspaces = request.app.state.workspace_services
    if workspaces is None:
        raise not_a_hub("hub")
    return HubOperations(
        workspaces,
        request.app.state.workspace_runtimes,
        lambda: request.app.state.oauth_server,
        lambda: getattr(request.app.state, "lockout", None),
    )


HubDep = Annotated[HubOperations, Depends(hub_service)]


def documented(name: str, *errors: int) -> dict[str, Any]:
    """The route arguments that make a route udl's operation called `name`: its operationId,
    summary and description, and the errors (ErrorInfo) it may answer with."""
    return documented_op(operations()[name], *errors)


def documented_op(op: Operation, *errors: int) -> dict[str, Any]:
    """The route arguments that make a route the operation `op` (see documented())."""
    return {
        "operation_id": op.name,
        "summary": op.summary,
        "description": op.description,
        "responses": {status: {"model": ErrorInfo} for status in errors},
    }
