"""UniversalMesh plugin -- entry point.

Reads one or more UniversalMesh gateways over the network (their own web
server's JSON) and shows them on a page and a topbar chip. Nothing here goes
through the packet pipeline or a radio on this Meshpoint: the gateway does the
LoRa part.

Imports are deferred into ``register()`` so the other modules can be tested
without FastAPI.
"""

from __future__ import annotations


def register(reg) -> None:
    from . import routes, state
    from .history import History
    from .service import UniversalMeshService

    state.init(reg.config)
    reg.add_router(routes.router)

    def build(context) -> UniversalMeshService:
        return UniversalMeshService(history=History(context.pipeline.database))

    def wire(service, _context) -> None:
        routes.init_routes(service)

    reg.add_service("universalmesh", build, wire)
