
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import requests
import logging
import subprocess
import jwt
import time

app = FastAPI(
    title="Canonical Metrics Authorization Gateway"
)

# --------------------------------------------------
# SERVICE CONFIGURATION
# --------------------------------------------------

OPENFGA_URL = "http://localhost:8082"
OPA_URL = "http://localhost:8181"
CUBE_URL = "http://localhost:4000"

STORE_ID = "01M9QFB168Q4WGFTN1GDREAHJD"
MODEL_ID = "01M9SX1TYW5DNXRKYNK3XPZG2S"

ROLES = {"admin", "analyst", "manager", "viewer"}

# --------------------------------------------------
# AUDIT LOGGING
# --------------------------------------------------

logging.basicConfig(
    filename="authorization_audit.log",
    level=logging.INFO,
    format="%(asctime)s | %(message)s"
)

# --------------------------------------------------
# CANONICAL METRIC DEFINITIONS
# --------------------------------------------------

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

# --------------------------------------------------
# REQUEST MODEL
# --------------------------------------------------

class AuthorizationRequest(BaseModel):
    user: str
    role: str
    metric: str
    department: str
    metric_department: str


# --------------------------------------------------
# OPENFGA CHECK
# --------------------------------------------------

def check_openfga(user, relation, obj):

    payload = {
        "authorization_model_id": MODEL_ID,
        "tuple_key": {
            "user": user,
            "relation": relation,
            "object": obj
        }
    }

    response = requests.post(
        f"{OPENFGA_URL}/stores/{STORE_ID}/check",
        json=payload,
        timeout=5
    )

    response.raise_for_status()

    return response.json().get("allowed", False)


# --------------------------------------------------
# OPA POLICY CHECK
# --------------------------------------------------

def check_opa(request, metric_info):

    payload = {
        "input": {
            "role": request.role,
            "metric": request.metric,
            "metric_classification": metric_info["classification"],
            "department": request.department,
            "metric_department": request.metric_department
        }
    }

    response = requests.post(
        f"{OPA_URL}/v1/data/canonical/metrics/allow",
        json=payload,
        timeout=5
    )

    response.raise_for_status()

    return response.json().get("result", False) is True


# --------------------------------------------------
# CUBE API SECRET
# --------------------------------------------------

def get_cube_secret():

    result = subprocess.run(
        [
            "docker",
            "exec",
            "cube-local",
            "node",
            "-p",
            "process.env.CUBEJS_API_SECRET"
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=10
    )

    secret = result.stdout.strip()

    if not secret:
        raise RuntimeError("Cube API secret is missing")

    return secret


# --------------------------------------------------
# GENERATE CUBE JWT
# --------------------------------------------------

def create_cube_token(user, role, department):

    secret = get_cube_secret()

    payload = {
        "securityContext": {
            "user": user,
            "groups": [role],
            "department": department
        },
        "iat": int(time.time()),
        "exp": int(time.time()) + 300
    }

    return jwt.encode(
        payload,
        secret,
        algorithm="HS256"
    )


# --------------------------------------------------
# COMBINED METRIC AUTHORIZATION
# --------------------------------------------------

def evaluate_authorization(request):

    if request.metric not in METRICS:
        raise HTTPException(
            status_code=400,
            detail="Unknown metric"
        )

    if request.role not in ROLES:
        raise HTTPException(
            status_code=400,
            detail="Unknown role"
        )

    metric_info = METRICS[request.metric]

    try:

        fga_allowed = check_openfga(
            request.user,
            "viewer",
            f"metric:{metric_info['id']}"
        )

        opa_allowed = check_opa(
            request,
            metric_info
        )

    except requests.RequestException:

        logging.exception(
            "Authorization service unavailable"
        )

        raise HTTPException(
            status_code=503,
            detail="Authorization service unavailable"
        )

    return metric_info, fga_allowed, opa_allowed


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.get("/health")
def health():

    return {
        "status": "healthy"
    }


# --------------------------------------------------
# METRIC AUTHORIZATION ENDPOINT
# --------------------------------------------------

@app.post("/authorize")
def authorize(request: AuthorizationRequest):

    metric_info, fga_allowed, opa_allowed = (
        evaluate_authorization(request)
    )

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


# --------------------------------------------------
# CUBE QUERY ENDPOINT WITH AUTHORIZATION + RLS
# --------------------------------------------------

@app.post("/query")
def query_metric(request: AuthorizationRequest):

    # STEP 1: Verify actual role membership in OpenFGA

    try:

        role_allowed = check_openfga(
            request.user,
            "member",
            f"group:{request.role}"
        )

    except requests.RequestException:

        logging.exception(
            "OpenFGA role verification failed"
        )

        raise HTTPException(
            status_code=503,
            detail="OpenFGA role verification unavailable"
        )

    if not role_allowed:

        logging.warning(
            "user=%s claimed_role=%s decision=DENY "
            "reason=ROLE_MISMATCH",
            request.user,
            request.role
        )

        raise HTTPException(
            status_code=403,
            detail="User does not belong to the requested role"
        )

    # STEP 2: Check metric permissions through OpenFGA and OPA

    metric_info, fga_allowed, opa_allowed = (
        evaluate_authorization(request)
    )

    if not (fga_allowed and opa_allowed):

        logging.info(
            "user=%s role=%s metric=%s "
            "openfga=%s opa=%s decision=DENY",
            request.user,
            request.role,
            request.metric,
            fga_allowed,
            opa_allowed
        )

        raise HTTPException(
            status_code=403,
            detail="Access denied for this metric"
        )

    # STEP 3: Generate short-lived Cube JWT

    try:

        token = create_cube_token(
            request.user,
            request.role,
            request.department
        )

    except Exception:

        logging.exception(
            "Cube token generation failed"
        )

        raise HTTPException(
            status_code=503,
            detail="Could not generate Cube authentication token"
        )

    # STEP 4: Construct query on the server

    cube_query = {
        "measures": [request.metric],
        "limit": 1000
    }

    # STEP 5: Forward authorized query to Cube

    try:

        cube_response = requests.post(
            f"{CUBE_URL}/cubejs-api/v1/load",
            json={
                "query": cube_query
            },
            headers={
                "Authorization": token
            },
            timeout=60
        )

        cube_response.raise_for_status()

    except requests.RequestException:

        logging.exception(
            "Cube query failed for user=%s metric=%s",
            request.user,
            request.metric
        )

        raise HTTPException(
            status_code=502,
            detail="Cube query execution failed"
        )

    # STEP 6: Record successful query

    logging.info(
        "user=%s role=%s metric=%s "
        "openfga=True opa=True decision=ALLOW "
        "cube_query=SUCCESS",
        request.user,
        request.role,
        request.metric
    )

    # STEP 7: Return result

    return {
        "decision": "ALLOW",
        "user": request.user,
        "metric": request.metric,
        "authorization": {
            "openfga": fga_allowed,
            "opa": opa_allowed,
            "role_membership": role_allowed
        },
        "cube_result": cube_response.json()
    }
