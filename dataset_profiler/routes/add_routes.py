from dataset_profiler.routes import documents
from dataset_profiler.routes import profiler
from dataset_profiler.routes import health
from dataset_profiler.errors import ERROR_RESPONSES


def initialize_routes(app):
    app.include_router(profiler.router, responses=ERROR_RESPONSES)
    app.include_router(documents.router, responses=ERROR_RESPONSES)
    app.include_router(health.router)
