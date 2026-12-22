"""
-----------
- deps.py -
-----------

What the routes share: the app's service, and the docs each route takes from its operation
"""

# System Imports
from typing import Annotated, Any

# Package Imports
from fastapi import Depends, Request

# Local Imports
from udl.core.operations import Operation, current_workspace, operations
from udl.core.service import UDLService
from udl.errors import ErrorInfo
from udl.hub.config import not_a_hub
from udl.hub.operations import HubOperations


async def service(request: Request) -> UDLService:
    """The app's service (its lifespan starts and closes it), or on a hub the service of the
    workspace the request asks for."""
    workspaces = request.app.state.workspace_services
    name = current_workspace.get() or "default"
    if workspaces is None:
        if name != "default":
            raise not_a_hub(name)
        return request.app.state.service
    return await workspaces.get(name)


ServiceDep = Annotated[UDLService, Depends(service)]


async def hub_service(request: Request) -> HubOperations:
    """The hub's workspace operations, on the app's started workspace services."""
    workspaces = request.app.state.workspace_services
    if workspaces is None:
        raise not_a_hub("hub")
    return HubOperations(workspaces, request.app.state.workspace_runtimes)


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
