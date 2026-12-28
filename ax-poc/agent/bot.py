"""Slack 봇 — HTTP Events API 방식.

Socket Mode 대신 Slack Events API(HTTP POST)로 이벤트를 받아 처리한다.
- FastAPI 서버에 /slack/events 엔드포인트
- Slack 요청 서명 검증 (X-Slack-Signature)
- challenge 응답 (Event Subscription 등록 확인)
- 메시지 이벤트 → handle_message()로 라우팅
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
import uuid
from datetime import date, timedelta
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
from slack_sdk.web import WebClient
from uvicorn import run as uvicorn_run

from classifier import ClassifyInput, Classifier
from llm_responder import _COMPLETION_SIGNALS
from solar_responder import SolarResponder
from extractor import extract_task, FollowupDecision


# ---- .env 로드 ----
load_dotenv()  # ax-poc/.env 파일을 읽어 os.environ에 반영


# ---- credential (환경변수 + .env) ----
def _pick_bot_token() -> str:
    """SLACK_ENV 태그에 따라 쓸 봇 토큰을 고르고, 주변 따옴표를 벗긴다."""
    env_tag = os.environ.get("SLACK_ENV", "MAIN").upper()
    if env_tag and env_tag != "MAIN":
        named = os.environ.get(f"SLACK_BOT_TOKEN_{env_tag}")
        if named:
            return _strip_quotes(named)
    default = os.environ.get("SLACK_BOT_TOKEN", "")
    return _strip_quotes(default)


def _strip_quotes(value: str) -> str:
    """값 양끝의 쌍따옴표/홑따옴표를 벗긴다."""
    if not value:
        return value
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("\"", "'"):
        return v[1:-1]
    return v


BOT_TOKEN = _pick_bot_token()
SLACK_SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "")

web_client = WebClient(token=BOT_TOKEN)
classifier = Classifier(responder=SolarResponder(api_key="up_jRGX6kX7XcSRb2tBFW42j7f1EgJT5"))

# 봇 자신의 user_id (자신 메시지 필터링용)
BOT_USER_ID = None
# 사람(실제 사용자) user_id (DM 팔로우업 대상, 테스트용)
HUMAN_USER_ID = "U0CULTW2S6R"  # JI SU KIM — 테스트 대상 사용자 ID

# 이벤트 중복 방지: 처리된 event_id 추적
_processed_event_ids: set = set()
_MAX_EVENT_ID_HISTORY = 1000

# 같은 사람 같은 텍스트 중복 방지
_processed_texts: Dict[str, float] = {}
_TEXT_DEDUP_WINDOW = 10

# 현황판 캔버스 정보
_canvas_id: Optional[str] = None

# 현황판 데이터 (간단 인메모리)
_pending_tasks: list = []
_completed_tasks: list = []


# -------------------------------------------------------------------
# 중복 방지 헬퍼
# -------------------------------------------------------------------

def _prune_processed_texts(now: float) -> None:
    cutoff = now - _TEXT_DEDUP_WINDOW
    to_del = [h for h, t in _processed_texts.items() if t < cutoff]
    for h in to_del:
        del _processed_texts[h]



# -------------------------------------------------------------------
# Slack 이벤트 헬퍼
# -------------------------------------------------------------------

def extract_mention_user_ids(text: str) -> list:
    """메시지 text에서 <@USERID> 패턴의 사용자 ID 추출."""
    if not text:
        return []
    return re.findall(r"<@([A-Z0-9]+)>", text)


def get_user_name(user_id: str) -> str:
    """사용자 ID → 표시 이름 (real_name 우선, 없으면 name, 최종적으로 user_id)."""
    if not user_id:
        return ""
    try:
        resp = web_client.users_info(user=user_id)
        user = resp["user"]
        return (
            user.get("real_name")
            or user.get("name")
            or user_id
        )
    except Exception:
        return user_id


# -------------------------------------------------------------------
# 메시지 발송
# -------------------------------------------------------------------

def send_dm(user_id: str, text: str) -> None:
    """사용자에게 DM 발송."""
    if not user_id:
        return
    try:
        dm = web_client.conversations_open(users=[user_id])
        channel = dm["channel"]["id"]
        web_client.chat_postMessage(channel=channel, text=text)
        print(f"[DM] → {user_id}({get_user_name(user_id)}): {text}")
    except Exception as e:
        print(f"[DM 실패] {user_id}: {e}")


def send_channel(channel_id: str, text: str) -> None:
    """채널에 메시지 게시."""
    if not channel_id:
        return
    try:
        web_client.chat_postMessage(channel=channel_id, text=text)
        print(f"[채널] → {channel_id}: {text}")
    except Exception as e:
        print(f"[채널 게시 실패] {channel_id}: {e}")


# -------------------------------------------------------------------
# 완료 감지
# -------------------------------------------------------------------

def _is_completion_text(text: str) -> bool:
    if not text:
        return False
    t = text.strip()
    for sig in _COMPLETION_SIGNALS:
        if sig in t:
            return True
    return False


# -------------------------------------------------------------------
# 완료 처리
# -------------------------------------------------------------------

def _complete_user_task(user_id: str, channel_id: str, fallback_assignee: str) -> bool:
    candidates = [t for t in _pending_tasks if t.get("assignee") == user_id or t.get("assignee") == fallback_assignee]
    if not candidates:
        candidates = [t for t in _pending_tasks if t.get("assignee") == user_id]
    if not candidates:
        return False

    completed_task = candidates[-1]
    _pending_tasks.remove(completed_task)
    _completed_tasks.append({
        "task_id": completed_task.get("task_id", str(uuid.uuid4())),
        "assignee": completed_task["assignee"],
        "content": completed_task["content"],
        "due": completed_task.get("due", ""),
        "source": completed_task.get("source", ""),
        "created_at": completed_task.get("created_at", ""),
        "completed_at": time.strftime("%m/%d %H:%M"),
    })
    update_summary_message(channel_id)
    return True


# -------------------------------------------------------------------
# 메시지 이벤트 처리 (Socket Mode → Events API 공통 핵심)
# -------------------------------------------------------------------

def handle_message(event: Dict[str, Any]) -> None:
    """메시지 이벤트 1건 처리: classify → extract → followup 결정 → 발송."""
    print(f"[DEBUG] 수신된 메시지: user={event.get('user')}, channel={event.get('channel')}, text={event.get('text', '')[:50]}")

    # 봇 자신 메시지 제외
    if BOT_USER_ID and event.get("user") == BOT_USER_ID:
        print(f"[DEBUG] 봇 메시지 스킵: user={event.get('user')}")
        return
    # 봇 메시지(subtype) 제외
    if event.get("subtype") == "bot_message":
        return
    # user가 없거나 텍스트가 비어 있으면 처리 중단
    if not event.get("user") or not event.get("text", "").strip():
        print(f"[DEBUG] 스킵: user 없음 또는 빈 텍스트 (user={event.get('user')})")
        return

    try:
        text = event.get("text", "")
        user_id = event.get("user", "")
        channel_id = event.get("channel", "")
        ts = event.get("ts", "")

        # 같은 사람 같은 텍스트 중복 방지
        if text and user_id:
            _prune_processed_texts(time.time())
            text_hash = hashlib.md5(f"{user_id}:{text}".encode()).hexdigest()
            now = time.time()
            last_processed = _processed_texts.get(text_hash)
            if last_processed and now - last_processed < _TEXT_DEDUP_WINDOW:
                print(f"[DEBUG] 텍스트 중복 스킵({_TEXT_DEDUP_WINDOW}s): user={user_id}, text={text[:30]}...")
                return
            _processed_texts[text_hash] = now

        # 멘션 사용자 ID 추출
        mention_ids = extract_mention_user_ids(text)
        mentions = [
            {"user_id": uid, "user_name": get_user_name(uid)}
            for uid in mention_ids
        ]

        inp = ClassifyInput(
            text=text,
            sender={"user_id": user_id, "user_name": get_user_name(user_id)},
            ts=ts,
            channel={"channel_id": channel_id, "channel_name": None},
            mentions=mentions,
            is_dm=False,
        )

        print(f"[DEBUG] classify 호출전: text={text[:50]}, mentions={mention_ids}")
        classify_result = classifier.classify(inp)
        print(f"[DEBUG] 분류 결과: category={classify_result.category}, reason={classify_result.reason}, confidence={classify_result.confidence}, signals={classify_result.signals}")
        task = extract_task(classify_result, inp)
        print(f"[DEBUG] 추출 결과: assignee={task.assignee}, task_description={(task.task_description[:40] if task.task_description else '없음')}, due={task.due}")

        # 현황판 데이터 갱신 (업무지시 태스크만)
        if classify_result.category == "업무지시" and task.task_description:
            created_at = ""
            if ts:
                try:
                    created_at = time.strftime("%m/%d %H:%M", time.localtime(float(ts)))
                except (ValueError, OSError):
                    created_at = ""
            else:
                created_at = ""
            # 스레드 영구링크 미리 조회·저장 (클릭 시 바로 스레드로 이동)
            message_ts = ts or ""
            permalink = None
            if message_ts and channel_id:
                try:
                    resp = web_client.chat_getPermalink(channel=channel_id, message_ts=message_ts)
                    if resp.get("ok"):
                        permalink = resp.get("permalink")
                except Exception:
                    permalink = None
            task_info = {
                "task_id": str(uuid.uuid4()),
                "assignee": task.assignee,
                "content": task.task_description,
                "due": task.due or "",
                "source": f"#{channel_id}",
                "created_at": created_at,
                "message_ts": message_ts,
                "permalink": permalink,
            }
            _pending_tasks.append(task_info)
            update_summary_message(channel_id)

        # 스레드 reply 완료 처리 (부모 메시지 스레드에 '완료' 작성)
        thread_ts = event.get("thread_ts", "")
        if thread_ts and _is_completion_text(text):
            matched = [t for t in _pending_tasks if t.get("message_ts") == thread_ts]
            if matched:
                completed_task = matched[-1]
                _pending_tasks.remove(completed_task)
                _completed_tasks.append({
                    "task_id": completed_task.get("task_id", str(uuid.uuid4())),
                    "assignee": completed_task["assignee"],
                    "content": completed_task["content"],
                    "due": completed_task.get("due", ""),
                    "source": completed_task.get("source", ""),
                    "created_at": completed_task.get("created_at", ""),
                    "completed_at": time.strftime("%m/%d %H:%M"),
                })
                update_summary_message(channel_id)
                send_dm(user_id, f"[업무 완료 확인] '{completed_task['content']}' 스레드에 완료 작성주셔서 처리되었습니다.")
                print(f"[DEBUG] 스레드 완료 처리: parent_ts={thread_ts}, user={user_id}")
            else:
                print(f"[DEBUG] 스레드 완료 대상 task 없음 (thread_ts={thread_ts})")

        # 완료 처리
        if _is_completion_text(text) and not task.task_description:
            print(f"[DEBUG] 완료 메시지 감지: user={user_id}, text={text[:50]}")
            candidates = [t for t in _pending_tasks if t.get("assignee") == user_id]
            if not candidates:
                candidates = [t for t in _pending_tasks if t.get("assignee") == task.assignee]
            if candidates:
                completed_task = candidates[-1]
                _pending_tasks.remove(completed_task)
                _completed_tasks.append({
                    "task_id": completed_task.get("task_id", str(uuid.uuid4())),
                    "assignee": completed_task["assignee"],
                    "content": completed_task["content"],
                    "due": completed_task.get("due", ""),
                    "source": completed_task.get("source", ""),
                    "created_at": completed_task.get("created_at", ""),
                    "completed_at": time.strftime("%m/%d %H:%M"),
                })
                update_summary_message(channel_id)
                send_dm(user_id, f"[업무 완료 확인] '{completed_task['content']}' 완료 처리되었습니다.")
                print(f"[DEBUG] 완료 처리: {completed_task['content']} → 완료 (user={user_id})")
            else:
                print(f"[DEBUG] 완료 대상 pending task 없음 (user={user_id})")

        followup = FollowupDecision(task, channel_info={"channel_id": channel_id, "channel_name": None})

        print(f"[DEBUG] 팔로우업 분기 결정: assignee={task.assignee}, task_description={(task.task_description[:30] if task.task_description else '없음')}")
        if task.assignee and task.assignee != "미지정":
            is_human = (
                task.assignee != BOT_USER_ID
                and (HUMAN_USER_ID is None or task.assignee == HUMAN_USER_ID)
            )
            print(f"[DEBUG] is_human={is_human} (assignee={task.assignee}, bot={BOT_USER_ID}, human={HUMAN_USER_ID})")
            if is_human:
                print(f"[DEBUG] DM 발송: to={task.assignee}")
                send_dm(task.assignee, followup.followup_message_template)
            else:
                send_channel(channel_id, f"[업무 팔로우업] 담당자(<@{task.assignee}>)에게 확인 요청: '{task.task_description}'")
        elif task.task_description:
            print(f"[DEBUG] 담당자 미지정 분기: 채널 팔로우업")
            send_channel(channel_id, followup.followup_message_template)
        # else: 빈 Task(비업무/미분류/DM배제) → 알림 없음

    except Exception as e:
        print(f"[ERROR] handle_message 예외 발생: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()


# -------------------------------------------------------------------
# HTTP Events API 엔드포인트
# -------------------------------------------------------------------

app = FastAPI()
SLACK_EVENTS_PATH = "/slack/events"


@app.get("/health")
async def health() -> dict:
    """서버 생존 확인용 헬스체크 (ngrok 터널 검증용)."""
    return {"status": "ok", "path": SLACK_EVENTS_PATH, "bot_user_id": BOT_USER_ID}


def _verify_signature(body: bytes, signature: str, timestamp: str, secret: str) -> bool:
    """Slack 요청 서명 검증 (v0)."""
    if not signature.startswith("v0="):
        return False
    if not timestamp:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False

    import time as _time
    if abs(_time.time() - ts) > 60 * 5:
        return False

    basestring = f"v0:{timestamp}:{body.decode('utf-8', errors='replace')}".encode("utf-8")
    expected = "v0=" + hmac.new(
        secret.encode("utf-8"), basestring, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


@app.post(SLACK_EVENTS_PATH)
async def slack_events(request: Request) -> JSONResponse:
    """Slack Events API POST 처리."""
    # ===== 모든 들어오는 요청 로깅 (디버깅용) =====
    print(f"[DEBUG-ALL] ── 요청 시작 ──")
    print(f"[DEBUG-ALL] method={request.method}")
    print(f"[DEBUG-ALL] url={request.url}")
    print(f"[DEBUG-ALL] path={request.url.path}")
    headers = dict(request.headers)
    print(f"[DEBUG-ALL] headers={headers}")
    body = await request.body()
    print(f"[DEBUG-ALL] body={body[:2000]}")
    print(f"[DEBUG-ALL] ── 요청 끝 ──")

    headers = request.headers

    # 서명 검증
    if SLACK_SIGNING_SECRET:
        signature = headers.get("x-slack-signature", "")
        timestamp = headers.get("x-slack-request-timestamp", "")
        if not _verify_signature(body, signature, timestamp, SLACK_SIGNING_SECRET):
            raise HTTPException(status_code=401, detail="서명 검증 실패")

    # challenge 응답 (Event Subscription 등록 확인)
    body_json = await request.json()
    if body_json.get("type") == "url_verification":
        return JSONResponse(content={"challenge": body_json.get("challenge")})

    event = body_json.get("event", {})
    event_type = event.get("type", "")
    event_id = body_json.get("event_id", "")

    # 중복 이벤트 스킵
    if event_id and event_id in _processed_event_ids:
        print(f"[DEBUG] 중복 이벤트 스킵: {event_id}")
        return JSONResponse(content={"ok": True})

    print(f"[DEBUG] 이벤트 수신: type={event_type}, event_id={event_id}")

    if event_type == "message":
        handle_message(event)
        if event_id:
            _processed_event_ids.add(event_id)
            print(f"[DEBUG] 처리 완료: {event_id}")

    return JSONResponse(content={"ok": True})


# -------------------------------------------------------------------
# 마감임박·긴급 판단 헬퍼
# -------------------------------------------------------------------

def _parse_due_to_date_range(due_text: str) -> Optional[tuple]:
    """due 텍스트에서 (시작날짜, 종료날짜)를 추정해 반환한다. date 객체 튜플.
    '오늘' → 오늘, '내일' → 내일, '금요일까지' → 다음 금요일, 'MM/DD' → 해당 날짜 등."""
    if not due_text:
        return None
    today = date.today()
    text = due_text.strip()

    if "오늘" in text:
        return (today, today)
    if "내일" in text:
        return (today + timedelta(days=1), today + timedelta(days=1))
    if "모레" in text:
        return (today + timedelta(days=2), today + timedelta(days=2))

    if "이번 주" in text or "금주" in text:
        weekday = today.weekday()
        days_to_fri = (4 - weekday) % 7
        if days_to_fri == 0:
            days_to_fri = 7
        return (today, today + timedelta(days=days_to_fri))

    if "다음 주" in text:
        weekday = today.weekday()
        days_to_next_mon = (7 - weekday) % 7 or 7
        next_mon = today + timedelta(days=days_to_next_mon)
        return (next_mon, next_mon + timedelta(days=4))

    for day_kr, weekday_num in [("월요일", 0), ("화요일", 1), ("수요일", 2),
                                  ("목요일", 3), ("금요일", 4), ("토요일", 5), ("일요일", 6),
                                  ("월", 0), ("화", 1), ("수", 2), ("목", 3), ("금", 4), ("토", 5), ("일", 6)]:
        if day_kr in text:
            weekday = today.weekday()
            days_ahead = (weekday_num - weekday) % 7
            if days_ahead == 0:
                days_ahead = 7
            return (today, today + timedelta(days=days_ahead))

    import re as _re
    m = _re.search(r"(\d{1,2})[./-](\d{1,2})", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        try:
            d = date(today.year, month, day)
            if d < today:
                d = date(today.year + 1, month, day)
            return (d, d)
        except ValueError:
            pass

    return None


_URGENT_SIGNALS = ["급하게", " ASAP", "급함", " 빨리", "바로", "즉시", "긴급", "오늘 중", "오늘내로"]


def _is_today_due(due_text: str) -> bool:
    """due 텍스트의 마감일이 오늘이면 True."""
    if not due_text:
        return False
    r = _parse_due_to_date_range(due_text)
    if r:
        _, end = r
        return end == date.today()
    # 텍스트에 '오늘' 명시
    if "오늘" in due_text:
        return True
    return False


def _is_urgent_due(due_text: str) -> bool:
    """긴급 마감 여부. 오늘·내일 마감 또는 긴급 신호 포함 시 True."""
    if not due_text:
        return False
    r = _parse_due_to_date_range(due_text)
    if r:
        _, end = r
        if end == date.today() or end == date.today() + timedelta(days=1):
            return True
    return any(s in due_text for s in _URGENT_SIGNALS)


# -------------------------------------------------------------------
# 현황판 캔버스 (markdown, 4섹션 + 담당자별)
# -------------------------------------------------------------------

def _build_summary_markdown() -> str:
    """캔버스에 표시할 현황판 markdown 문자열(카드형·개별블록)을 반환한다.
    각 업무는 '담당자 — 내용 · due' 한 줄로 하나의 블록을 이루고,
    섹션은 헤더 줄로 구분한다. 드래그 시 항목 전체가 움직이도록 구성한다."""
    urgent = [t for t in _pending_tasks if t.get("urgency") == "긴급" or _is_today_due(t.get("due"))]
    imminent = [t for t in _pending_tasks if not (t.get("urgency") == "긴급" or _is_today_due(t.get("due"))) and _is_urgent_due(t.get("due"))]
    in_progress = [t for t in _pending_tasks if t.get("urgency") != "긴급" and not _is_urgent_due(t.get("due"))]

    def _task_line(t: dict) -> str:
        assignee = t.get("assignee", "미지정")
        aname = get_user_name(assignee)
        content = t.get("content", "")
        due = t.get("due", "")
        due_str = f" · *{due}*" if due else ""
        permalink = t.get("permalink")
        link = f" [📎]({permalink})" if permalink else ""
        return f"- **{aname}**: {content}{due_str}{link}"

    def _completed_task_line(t: dict) -> str:
        assignee = t.get("assignee", "미지정")
        aname = get_user_name(assignee)
        content = t.get("content", "")
        completed_at = t.get("completed_at", "-")
        return f"- ~~{aname}~~ {content} (완료: {completed_at})"

    # -------------------------------------------------------------------
    # 섹션 헬퍼
    # -------------------------------------------------------------------
    def _section(title: str, emoji: str, tasks: list, line_builder) -> str:
        n = len(tasks)
        block = []
        block.append(f"## {emoji} {title} ({n}건)")
        if not tasks:
            block.append("없음")
        else:
            for t in tasks:
                block.append(line_builder(t))
        return "\n".join(block)

    parts = []
    parts.append("# 📊 업무 현황판")
    total = len(_pending_tasks) + len(_completed_tasks)
    parts.append(f"총 {total}건")
    parts.append("")

    # 긴급
    parts.append(_section("긴급", "🚨", urgent, _task_line))
    parts.append("")
    parts.append(_section("마감임박", "⚠️", imminent, _task_line))
    parts.append("")
    parts.append(_section("진행중", "🔴", in_progress, _task_line))
    parts.append("")

    # 완료 섹션 — 맨 밑, 드래그하여 이동하지 마세요 (확인용 공간)
    done_n = len(_completed_tasks)
    done_block = []
    done_block.append(f"## 🔒 완료된 업무 ({done_n}건) — ⚠ 이 섹션은 확인용입니다. 업무를 다른 섹션으로 옮기려면 스레드에 '완료 취소'라고 남겨주세요.")
    if not _completed_tasks:
        done_block.append("없음")
    else:
        for t in _completed_tasks:
            done_block.append(_completed_task_line(t))
    parts.append("\n".join(done_block))

    return "\n".join(parts)


def update_summary_message(channel_id: str) -> None:
    """채널의 현황판 캔버스 내용을 갱신한다. 없으면 새로 만든다."""
    global _canvas_id
    markdown = _build_summary_markdown()
    document_content = {"type": "markdown", "markdown": markdown}
    if _canvas_id:
        try:
            web_client.canvases_edit(
                canvas_id=_canvas_id,
                changes=[{
                    "operation": "replace",
                    "document_content": document_content,
                }],
            )
            print(f"[DEBUG] 캔버스 갱신: canvas_id={_canvas_id}")
        except Exception as e:
            print(f"[DEBUG] 캔버스 갱신 실패: {e}")
            _create_summary_canvas(channel_id)
    else:
        _create_summary_canvas(channel_id)


def _create_summary_canvas(channel_id: str) -> None:
    """채널에 현황판 캔버스를 새로 생성하고 canvas_id를 저장한다."""
    global _canvas_id
    markdown = _build_summary_markdown()
    document_content = {"type": "markdown", "markdown": markdown}
    try:
        response = web_client.canvases_create(
            title="📊 업무 현황판",
            document_content=document_content,
            channel_id=channel_id,
        )
        _canvas_id = response.get("canvas_id")
        if _canvas_id:
            print(f"[DEBUG] 캔버스 생성: canvas_id={_canvas_id}, channel={channel_id}")
        else:
            print(f"[DEBUG] 캔버스 생성 응답에 canvas_id 없음: {response}")
    except Exception as e:
        print(f"[DEBUG] 캔버스 생성 실패: {e}")


# -------------------------------------------------------------------
# 테스트 데이터 시드 (POC용)
# -------------------------------------------------------------------

_TEST_USERS = {
    "U0D0CPC65BM": "TestSolar",
    "U0CULTW2S6R": "JI SU KIM",
    "U0ABC12345": "김수진",
    "U0DEF67890": "박진호",
    "U0GHI01234": "이소라",
}


def _seed_test_data() -> None:
    """POC 테스트용 데이터를 인메모리에 채운다. (봇 재시작 시 재시드)"""
    now = time.strftime("%m/%d %H:%M")
    _pending_tasks.clear()
    _completed_tasks.clear()

    # 긴급
    _pending_tasks.append({
        "task_id": "t-urgent-1",
        "assignee": "U0CULTW2S6R",
        "content": "고객사 미팅 잡기까지",
        "due": "오늘까지",
        "urgency": "긴급",
        "source": "#solar-poc-test",
        "created_at": now,
        "message_ts": "1700000000.000000",
        "permalink": None,
    })
    _pending_tasks.append({
        "task_id": "t-urgent-2",
        "assignee": "U0DEF67890",
        "content": "발표 슬라이드 긴급 수정",
        "due": "오늘 낮 3시까지",
        "urgency": "긴급",
        "source": "#solar-poc-test",
        "created_at": now,
        "message_ts": "1700000001.000000",
        "permalink": None,
    })

    # 마감임박 (내일 마감)
    _pending_tasks.append({
        "task_id": "t-imminent-1",
        "assignee": "U0D0CPC65BM",
        "content": "AX 보고서 초안 작성",
        "due": "내일",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
        "message_ts": "1700000002.000000",
        "permalink": None,
    })
    _pending_tasks.append({
        "task_id": "t-imminent-2",
        "assignee": "U0CULTW2S6R",
        "content": "2차 검토 의견 정리",
        "due": "내일",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
        "message_ts": "1700000003.000000",
        "permalink": None,
    })
    _pending_tasks.append({
        "task_id": "t-imminent-3",
        "assignee": "U0GHI01234",
        "content": "디자인 시안 A안 revisions",
        "due": "12/29",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
        "message_ts": "1700000004.000000",
        "permalink": None,
    })

    # 진행중
    _pending_tasks.append({
        "task_id": "t-progress-1",
        "assignee": "U0D0CPC65BM",
        "content": "AX 컨설팅 보고서 종합 작성",
        "due": "12/30",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
    })
    _pending_tasks.append({
        "task_id": "t-progress-2",
        "assignee": "U0CULTW2S6R",
        "content": "매출 데이터 정리",
        "due": "12/31",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
    })
    _pending_tasks.append({
        "task_id": "t-progress-3",
        "assignee": "U0ABC12345",
        "content": "재무제표 분석",
        "due": "12/30",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
    })
    _pending_tasks.append({
        "task_id": "t-progress-4",
        "assignee": "U0DEF67890",
        "content": "발표 PPT 제작",
        "due": "12/31",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
    })
    _pending_tasks.append({
        "task_id": "t-progress-5",
        "assignee": "U0GHI01234",
        "content": "디자인 시안 B안 작업",
        "due": "12/30",
        "urgency": None,
        "source": "#solar-poc-test",
        "created_at": now,
    })

    # 완료
    _completed_tasks.append({
        "task_id": "t-done-1",
        "assignee": "U0D0CPC65BM",
        "content": "엑셀 파일 전송",
        "due": "12/27",
        "source": "#solar-poc-test",
        "created_at": "12/27 09:00",
        "completed_at": "12/27 17:30",
    })
    _completed_tasks.append({
        "task_id": "t-done-2",
        "assignee": "U0CULTW2S6R",
        "content": "1차 보고서 초안 공유",
        "due": "12/26",
        "source": "#solar-poc-test",
        "created_at": "12/26 10:00",
        "completed_at": "12/26 16:00",
    })


# -------------------------------------------------------------------
# 진입점
# -------------------------------------------------------------------

def main() -> None:
    global BOT_USER_ID
    if not BOT_TOKEN:
        print("환경변수 SLACK_BOT_TOKEN 필요")
        print("  export SLACK_BOT_TOKEN=xoxb-...")
        return

    # POC 테스트 데이터 시드
    _seed_test_data()
    markdown_preview = _build_summary_markdown()
    print(f"[POC] 테스트 데이터 시드 완료: 진행중 {len(_pending_tasks)}건, 완료 {len(_completed_tasks)}건")
    print("[POC] 현황판 미리보기:")
    print(markdown_preview)
    print("=" * 60)

    # 봇 자신의 user_id 조회
    try:
        auth = web_client.auth_test()
        BOT_USER_ID = auth["user_id"]
        print(f"봇 user_id: {BOT_USER_ID}")
    except Exception as e:
        print(f"auth.test 오류: {e}")
        print("봇 실행은 계속합니다 (BOT_USER_ID=None 상태로 메시지 필터링 주의)")

    print(f"========================================")
    print(f" 봇 user_id (멘션 확인용): {BOT_USER_ID}")
    print(f"  → Slack에서 @멘션 시 텍스트에 <@{BOT_USER_ID}> 가 포함되어야 이벤트가 발생합니다")
    print(f"========================================")
    print(f"Events API 서버 시작: http://0.0.0.0:8001{SLACK_EVENTS_PATH}")
    print("Slack Event Subscriptions Request URL에 https://<ngrok_URL>/slack/events 등록 필요")
    print("Ctrl-C로 종료")

    uvicorn_run(app, host="0.0.0.0", port=8001, log_level="info")


if __name__ == "__main__":
    main()
