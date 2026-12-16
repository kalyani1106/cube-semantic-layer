from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import requests
import logging

app = FastAPI(title="Canonical Metrics Authorization Gateway")

# Existing local services
OPENFGA_URL = "http://localhost:8082"
OPA_URL = "http://localhost:8181"

STORE_ID = "01M9QFB168Q4WGFTN1GDREAHJD"
MODEL_ID = "01M9SX1TYW5DNXRKYNK3XPZG2S"

logging.basicConfig(
    filename="authorization_audit.log",
    level=logging.INFO,
    format="%(asctime)s | %(message)s"
)

METRICS = {
    "orders.total_revenue": {
        "id": "total_revenue",
        "classification": "confidential"
    },
    "orders.total_orders": {
        "id": "total_orders",
        "classification": "internal"
    },
    "orders.total_quantity": {
        "id": "total_quantity",
        "classification": "internal"
    },
    "orders.unique_customers": {
        "id": "unique_customers",
        "classification": "confidential"
    },
    "orders.average_order_value": {
        "id": "average_order_value",
        "classification": "confidential"
    }
}


class AuthorizationRequest(BaseModel):
    user: str
    role: str
    metric: str
    department: str
    metric_department: str


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.post("/authorize")
def authorize(request: AuthorizationRequest):

    if request.metric not in METRICS:
        raise HTTPException(status_code=400, detail="Unknown metric")

    if request.role not in {"admin", "analyst", "manager", "viewer"}:
        raise HTTPException(status_code=400, detail="Unknown role")

    metric_info = METRICS[request.metric]

    # 1. OpenFGA relationship check
    fga_payload = {
        "authorization_model_id": MODEL_ID,
        "tuple_key": {
            "user": request.user,
            "relation": "viewer",
            "object": f"metric:{metric_info['id']}"
        }
    }

    try:
        fga_response = requests.post(
            f"{OPENFGA_URL}/stores/{STORE_ID}/check",
            json=fga_payload,
            timeout=5
        )
        fga_response.raise_for_status()
        fga_allowed = fga_response.json().get("allowed", False)

    except requests.RequestException:
        logging.error(
            "user=%s metric=%s result=ERROR service=OpenFGA",
            request.user, request.metric
        )
        raise HTTPException(
            status_code=503,
            detail="OpenFGA authorization service unavailable"
        )

    # 2. OPA contextual policy check
    opa_payload = {
        "input": {
            "role": request.role,
            "metric": request.metric,
            "metric_classification": metric_info["classification"],
            "department": request.department,
            "metric_department": request.metric_department
        }
    }

    try:
        opa_response = requests.post(
            f"{OPA_URL}/v1/data/canonical/metrics/allow",
            json=opa_payload,
            timeout=5
        )
        opa_response.raise_for_status()
        opa_allowed = opa_response.json().get("result", False) is True

    except requests.RequestException:
        logging.error(
            "user=%s metric=%s result=ERROR service=OPA",
            request.user, request.metric
        )
        raise HTTPException(
            status_code=503,
            detail="OPA authorization service unavailable"
        )

    # 3. Combine both decisions
    allowed = fga_allowed and opa_allowed

    decision = "ALLOW" if allowed else "DENY"

    logging.info(
        "user=%s role=%s metric=%s department=%s "
        "openfga=%s opa=%s decision=%s",
        request.user,
        request.role,
        request.metric,
        request.department,
        fga_allowed,
        opa_allowed,
        decision
    )

    return {
        "user": request.user,
        "metric": request.metric,
        "openfga_allowed": fga_allowed,
        "opa_allowed": opa_allowed,
        "decision": decision
    }
