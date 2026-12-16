import json
import logging
import time
from typing import Any

import jwt
import requests
from fastapi import HTTPException

logger = logging.getLogger(__name__)


class CubeClient:
    """Client for communicating with the Cube Core REST API."""

    def __init__(self, cube_url: str, api_secret: str = ""):
        self.cube_url = cube_url.rstrip("/")
        self.api_secret = api_secret

    def create_token(self, security_context: dict[str, Any] | None = None) -> str | None:
        """Create a short-lived Cube API JWT when a secret is configured."""
        if not self.api_secret:
            return None

        now = int(time.time())
        payload: dict[str, Any] = {"iat": now, "exp": now + 300}
        if security_context:
            for key, value in security_context.items():
                if value is not None:
                    payload[key] = value

        return jwt.encode(
            payload,
            self.api_secret,
            algorithm="HS256",
        )

    def _headers(self, security_context: dict[str, Any] | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        token = self.create_token(security_context=security_context)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def get_metadata(self, timeout: int = 30, security_context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Fetch raw data model metadata from Cube Core."""
        url = f"{self.cube_url}/cubejs-api/v1/meta"
        try:
            response = requests.get(
                url,
                headers=self._headers(security_context=security_context),
                timeout=timeout,
            )
            if not response.ok:
                raise HTTPException(
                    status_code=502,
                    detail=f"Cube metadata endpoint returned HTTP {response.status_code}: {response.text[:1000]}",
                )
            return response.json()
        except requests.RequestException as exc:
            logger.error("Failed to fetch metadata from Cube: %s", exc)
            raise HTTPException(
                status_code=502,
                detail=f"Could not reach Cube API at {self.cube_url}: {exc}",
            ) from exc

    def load_query(
        self,
        query: dict[str, Any],
        timeout: int = 60,
        max_retries: int = 15,
        security_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a structured Cube query via the /cubejs-api/v1/load endpoint, handling Cube's asynchronous 'Continue wait' response."""
        url = f"{self.cube_url}/cubejs-api/v1/load"
        headers = self._headers(security_context=security_context)
        params = {"query": json.dumps(query)}

        for attempt in range(max_retries):
            try:
                response = requests.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=timeout,
                )
                if not response.ok:
                    err_text = response.text[:2000]
                    logger.error("Cube query execution error (HTTP %d): %s", response.status_code, err_text)
                    err_lower = err_text.lower()
                    if response.status_code == 401:
                        raise HTTPException(
                            status_code=401,
                            detail="Cube authentication failed.",
                        )
                    if (
                        response.status_code == 403
                        or "access denied" in err_lower
                        or "valid department required" in err_lower
                        or "hidden member" in err_lower
                    ):
                        raise HTTPException(
                            status_code=403,
                            detail="Access denied by semantic layer security policy.",
                        )
                    raise HTTPException(
                        status_code=502,
                        detail=f"Cube execution failed (HTTP {response.status_code}): {err_text}",
                    )
                data = response.json()
                if data.get("error") == "Continue wait":
                    logger.info("Cube query in progress (Continue wait), polling attempt %d...", attempt + 1)
                    time.sleep(1)
                    continue
                if "error" in data:
                    err_body = str(data["error"])
                    logger.error("Cube returned execution error in body: %s", err_body)
                    err_lower = err_body.lower()
                    if "access denied" in err_lower or "valid department required" in err_lower or "hidden member" in err_lower:
                        raise HTTPException(
                            status_code=403,
                            detail="Access denied by semantic layer security policy.",
                        )
                    raise HTTPException(
                        status_code=502,
                        detail=f"Cube query error: {err_body}",
                    )
                return data
            except HTTPException:
                raise
            except requests.RequestException as exc:
                logger.error("Cube API request exception: %s", exc)
                raise HTTPException(
                    status_code=502,
                    detail=f"Cube execution request failed: {exc}",
                ) from exc

        raise HTTPException(
            status_code=504,
            detail=f"Cube query timed out waiting for results after {max_retries} seconds.",
        )
