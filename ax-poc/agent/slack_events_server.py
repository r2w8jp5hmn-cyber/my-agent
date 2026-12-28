"""Slack Events API 임시 수신 서버 (테스트용).

- Slack이 Request URL로 보내는 POST를 받음
- Event Subscription 등록용 challenge 응답 처리
- 현재는 수신 확인용 로그만 출력, 실제 bot.py 이벤트 처리는 미연결
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from typing import Any, Dict

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

app = FastAPI()

# Slack 서명 검증용 시크릿 (환경변수 SLACK_SIGNING_SECRET)
SLACK_SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "")

SLACK_EVENTS_PATH = "/slack/events"


@app.post(SLACK_EVENTS_PATH)
async def slack_events(request: Request) -> JSONResponse:
    """Slack Events API POST 처리.

    - 서명 검증 (X-Slack-Signature, X-Slack-Request-Timestamp)
    - challenge 응답 (Event Subscription 등록 시)
    - 이벤트 수신 로그 출력
    """
    body = await request.body()
    headers = request.headers

    # --- 서명 검증 ---
    if SLACK_SIGNING_SECRET:
        signature = headers.get("x-slack-signature", "")
        timestamp = headers.get("x-slack-request-timestamp", "")
        if not _verify_signature(body, signature, timestamp, SLACK_SIGNING_SECRET):
            raise HTTPException(status_code=401, detail="서명 검증 실패")

    # --- challenge 응답 (Event Subscription 등록 확인용) ---
    body_json = await request.json()
    if body_json.get("type") == "url_verification":
        return JSONResponse(content={"challenge": body_json.get("challenge")})

    # --- 이벤트 수신 로그 ---
    logger.info("Slack 이벤트 수신: %s", body_json)
    event = body_json.get("event", {})
    event_type = event.get("type", "?")
    user = event.get("user", "?")
    text = (event.get("text") or "")[:80]
    logger.info("  type=%s user=%s text=%s", event_type, user, text)

    # bot.py 이벤트 처리 연결은 추후
    return JSONResponse(content={"ok": True})


def _verify_signature(body: bytes, signature: str, timestamp: str, secret: str) -> bool:
    """Slack 요청 서명 검증.

    v0 signature: sha256(timestamp + body)를 secret으로 HMAC-SHA256 후
    'v0={hex}' 형식과 비교.
    """
    if not signature.startswith("v0="):
        return False
    if not timestamp:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False

    # Slack은 요청 시각으로부터 5분 이내만 유효
    import time

    if abs(time.time() - ts) > 60 * 5:
        return False

    basestring = f"v0:{timestamp}:{body.decode('utf-8', errors='replace')}".encode(
        "utf-8"
    )
    expected = "v0=" + hmac.new(
        secret.encode("utf-8"), basestring, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
