import os
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from routers import analytics, ai
from routers import products

app = FastAPI(


@app.middleware("http")
async def demo_limits_middleware(request: Request, call_next):
    if os.getenv("DEMO_MODE", "false").lower() != "true":
        return await call_next(request)

    max_days = int(os.getenv("DEMO_MAX_DAYS", "180"))
    max_limit = int(os.getenv("DEMO_MAX_LIMIT", "1000"))

    days = request.query_params.get("days")
    limit = request.query_params.get("limit")

    if days is not None and int(days) > max_days:
        return JSONResponse(
            status_code=403,
            content={"detail": f"Demo mode: days cannot be greater than {max_days}"}
        )

    if limit is not None and int(limit) > max_limit:
        return JSONResponse(
            status_code=403,
            content={"detail": f"Demo mode: limit cannot be greater than {max_limit}"}
        )

    return await call_next(request)
    title="Forecast API",
    version="1.0.0"
)

app.include_router(analytics.router)
app.include_router(ai.router)
app.include_router(products.router)


@app.get("/")
async def root():
    return {"status": "ok"}
