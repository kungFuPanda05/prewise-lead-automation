from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader

from .config import build_workflow
from .schema import InstagramPayload, LeadEvent, WebsitePayload
from .store import CRMUnavailable, EventConflict
from .workflow import Workflow


def create_app(workflow: Workflow | None = None, *, access_key: str | None = None) -> FastAPI:
    key_header = APIKeyHeader(name="X-Lead-Access-Key", auto_error=False)

    def require_access(supplied: str | None = Depends(key_header)):
        if not supplied or not compare_digest(supplied.encode(), access_key.encode()):
            raise HTTPException(401, "A valid access key is required")

    dependencies = [Depends(require_access)] if access_key else []
    api = FastAPI(title="Lead automation sandbox", version="0.1.0", dependencies=dependencies)
    flow = workflow or build_workflow()

    @api.exception_handler(RequestValidationError)
    async def invalid_payload(request: Request, error: RequestValidationError):
        errors = [{"loc": list(item["loc"]), "type": item["type"]} for item in error.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @api.exception_handler(EventConflict)
    async def conflicting_replay(request: Request, error: EventConflict):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @api.exception_handler(CRMUnavailable)
    async def crm_retry(request: Request, error: CRMUnavailable):
        return JSONResponse(status_code=503, content={"detail": "CRM unavailable, retry the same event ID"},
                            headers={"Retry-After": "3"})

    @api.get("/health")
    def health():
        flow.store.run(lambda conn: conn.execute("SELECT count(*) FROM leads").fetchone())
        return {"crm": "ok", "delivery": "simulation", "prompt": flow.extractor.version}

    @api.post("/webhooks/website")
    def website(payload: WebsitePayload):
        return flow.ingest(LeadEvent.website(payload))

    @api.post("/webhooks/instagram")
    def instagram(payload: InstagramPayload):
        return flow.ingest(LeadEvent.instagram(payload))

    @api.get("/crm/leads/{lead_id}")
    def lead(lead_id: str):
        result = flow.inspect(lead_id)
        if not result:
            raise HTTPException(404, "Lead not found")
        return result

    @api.get("/crm/review")
    def review():
        return flow.review_queue()

    @api.get("/crm/errors")
    def errors():
        return flow.errors()

    @api.post("/worker/tick")
    def tick():
        return flow.tick()

    return api
