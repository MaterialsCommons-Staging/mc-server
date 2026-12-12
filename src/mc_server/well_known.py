"""Serve the well-known documents (RFC 8615) of several applications under one ``/.well-known`` mount.

*httk-serve*'s ``compose_asgi_apps`` places each application at a mount path
of its own, answering the bare mount path with a redirect to its
trailing-slash form, so a document at one exact path, such as
``/.well-known/dspace-version``, cannot be a mount of its own.
[``create_well_known_app``][mc_server.well_known.create_well_known_app]
combines the applications serving such documents into one, mounted at
``/.well-known``.
"""

from collections.abc import AsyncIterator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager

from httk.serve.http import ServeApp
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send


class _Unchanged:
    """Pass a request to an application unchanged, with every method.

    A route given a plain function takes it for a request handler restricted to
    ``GET``; given this object, it passes every method through as ASGI, so the
    application answers a method it does not offer itself.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


def create_well_known_app(apps: Iterable[ServeApp]) -> ServeApp:
    """Combine applications that each answer fixed paths into one, to mount at ``/.well-known``.

    Each application serves the paths of its own routes, relative to
    ``/.well-known``, which must all be fixed paths, without parameters or
    mounts, such as
    [``create_tier1_discovery_app``][mc_server.tier1.api.create_tier1_discovery_app]
    at ``/mc-tier1-version``. A request for one of them reaches that
    application unchanged, with any method; any other path answers the plain
    ``404``, and a trailing-slash variant is not redirected. Each application's
    lifespan runs while the combined application's does, in the order given.

    Mount the result as ``ASGIAppMount("/.well-known", create_well_known_app(...))``:
    the composition answers a decoded path holding a control character itself
    before it reaches the combined application.

    :param apps: The applications, each serving paths no other one serves.
    :return: The combined application.
    :raises TypeError: If an application is not a Starlette application.
    :raises ValueError: If an application has a route that is not a fixed path
        or no route at all, or two applications serve the same path.
    """
    children: list[Starlette] = []
    routes: list[Route] = []
    served: set[str] = set()
    for app in apps:
        if not isinstance(app, Starlette):
            raise TypeError("every application must be a Starlette application")
        paths: list[str] = []
        for route in app.routes:
            if not isinstance(route, Route) or route.param_convertors:
                raise ValueError("a well-known application may only serve fixed paths")
            if route.path not in paths:
                paths.append(route.path)
        if not paths:
            raise ValueError("a well-known application must serve at least one path")
        if served.intersection(paths):
            raise ValueError("two well-known applications serve the same path")
        served.update(paths)
        children.append(app)
        routes.extend(Route(path, endpoint=_Unchanged(app)) for path in paths)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for child in children:
                await stack.enter_async_context(child.router.lifespan_context(child))
            yield

    well_known = Starlette(routes=routes, lifespan=lifespan)
    # Starlette builds a slash redirect's Location from the request's Host.
    well_known.router.redirect_slashes = False
    return well_known


def well_known_route(path: str) -> str:
    """Return the route, below ``/.well-known``, of a well-known document's origin path.

    :param path: Origin path of the document, such as ``/.well-known/mc-tier1-version``.
    :return: The path below ``/.well-known``, such as ``/mc-tier1-version``.
    :raises ValueError: If ``path`` is not one segment below ``/.well-known``.
    """
    name = path.removeprefix("/.well-known/")
    if name == path or not name or "/" in name:
        raise ValueError("a well-known path must be one segment below /.well-known")
    return "/" + name


__all__ = ["create_well_known_app", "well_known_route"]
