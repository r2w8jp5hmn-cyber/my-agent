"""Solar LLM 응답자 (LLMResponder 구현).

- Solar API(OpenAI 호환, base_url=https://api.upstage.ai/v1)로 분류 + 추출을 수행한다.
- 응답은 우선 JSON으로 받고, 파싱 실패 시 자연어 폴백 파싱을 시도한다.
- 폴백도 실패하면 classify_rule_based(규칙 기반)로 fallback한다.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

from openai import OpenAI

from llm_responder import LLMResponder, ClassificationResult, classify_rule_based

logger = logging.getLogger(__name__)

SOLAR_BASE_URL = "https://api.upstage.ai/v1"
SOLAR_MODEL = "solar-pro-4"
SOLAR_API_KEY_ENV = "SOLAR_API_KEY"


class SolarResponder(LLMResponder):
    """Solar LLM으로 업무지시/비업무 분류 및 태스크 정보 추출을 수행하는 응답자."""

    def __init__(self, api_key: Optional[str] = None, model: str = SOLAR_MODEL) -> None:
        self.model = model
        self._api_key = api_key or os.environ.get(SOLAR_API_KEY_ENV)
        self._client: Optional[OpenAI] = None

    def _get_client(self) -> OpenAI:
        if self._client is None:
            if not self._api_key:
                raise ValueError(
                    f"환경변수 {SOLAR_API_KEY_ENV} 또는 api_key 인자로 Solar API 키를 지정해야 합니다."
                )
            self._client = OpenAI(api_key=self._api_key, base_url=SOLAR_BASE_URL)
        return self._client

    def respond(
        self, text: str, metadata: Optional[Dict[str, Any]] = None
    ) -> ClassificationResult:
        try:
            return self._call_solar(text, metadata)
        except Exception as exc:
            logger.warning("Solar 호출 실패, 규칙 기반 fallback으로 대체: %s", exc)
            return classify_rule_based(text, metadata)

    # ------------------------------------------------------------------
    # Solar API 호출
    # ------------------------------------------------------------------

    def _call_solar(self, text: str, metadata: Optional[Dict[str, Any]]) -> ClassificationResult:
        client = self._get_client()

        prompt = self._build_prompt(text, metadata)

        completion = client.chat.completions.create(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
        )

        reply = completion.choices[0].message.content
        if not reply:
            raise RuntimeError("Solar 응답이 비어 있습니다.")

        return _parse_reply(reply, text, metadata)

    # ------------------------------------------------------------------
    # 프롬프트
    # ------------------------------------------------------------------

    def _build_prompt(self, text: str, metadata: Optional[Dict[str, Any]]) -> str:
        sender_name = ""
        mention_names = []
        if metadata:
            sender = metadata.get("sender") or {}
            sender_name = sender.get("user_name") or sender.get("user_id") or ""
            raw_mentions = metadata.get("mentions") or []
            mention_names = [
                f"{m.get('user_name') or m.get('user_id')}({m.get('user_id')})"
                for m in raw_mentions
                if isinstance(m, dict)
            ]

        mention_section = ""
        if mention_names:
            mention_section = "멘션된 사람: " + ", ".join(mention_names) + "\n"

        return (
            "당신은 Slack 메시지를 분류·추출하는 어시스턴트입니다.\n"
            "아래 메시지를 보고 다음 기준으로 판단하세요.\n\n"
            "1) category: 메시지가 실제 업무 지시/요청이면 '업무지시', "
            "단순 인사·잡담·짧은 반응·이모티콘 위주 등 업무가 아니면 '비업무'\n"
            "2) reason: 위 판단의 근거를 한 문장으로\n"
            "3) confidence: 0~1 사이 확신도 (작업지시/결과물/기한/담당자 명확성 등을 반영)\n"
            "4) assignee: 업무를 할당받은 사람. 멘션이나 문맥에서 뚜렷한 담당자가 있으면 "
            "그 사용자의 user_id, 없으면 빈 문자열\n"
            "5) task_description: 업무 내용. 업무가 아니면 빈 문자열\n"
            "6) due: 기한 표현(예: '금요일까지', '오늘 중' 등). 없으면 빈 문자열\n\n"
            "출력은 아래 JSON 형식만 사용하세요. 다른 텍스트는 붙이지 마세요.\n"
            "JSON 예시:\n"
            '{\n'
            '  "category": "업무지시",\n'
            '  "reason": "...",\n'
            '  "confidence": 0.8,\n'
            '  "assignee": "U0XXXXX",\n'
            '  "task_description": "...",\n'
            '  "due": "금요일까지"\n'
            '}\n\n'
            + mention_section
            + "수신자: " + (sender_name or "없음") + "\n"
            + "메시지: " + text
        )


# ------------------------------------------------------------------
# 응답 파싱
# ------------------------------------------------------------------

def _parse_reply(
    reply: str, text: str, metadata: Optional[Dict[str, Any]]
) -> ClassificationResult:
    """Solar 응답을 파싱한다. JSON 우선, 실패 시 자연어 폴백, 그마저 실패하면 규칙 기반."""
    # (1) JSON 시도
    try:
        obj = _try_parse_json(reply)
        if obj and _is_valid_classification_obj(obj):
            return _obj_to_result(obj, text, metadata)
    except Exception:
        pass

    # (2) 자연어 폴백 파싱
    nat = _parse_natural_language(reply, text)
    if nat is not None:
        return nat

    # (3) 모두 실패 → 규칙 기반 fallback
    return classify_rule_based(text, metadata)


def _try_parse_json(reply: str) -> Optional[Dict[str, Any]]:
    """들여쓰기/여러 JSON 블록이 섞인 응답에서도 첫 JSON 객체를 추출해 파싱."""
    stripped = reply.strip()

    # 전체 응답이 이미 JSON이면 바로 파싱
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # 코드 블록 마크다운(```json ... ```) 안의 JSON 추출
    match = re.search(r"\{[\s\S]*?\}", stripped)
    if match:
        try:
            candidate = json.loads(match.group(0))
            if isinstance(candidate, dict):
                return candidate
        except json.JSONDecodeError:
            pass

    return None


def _is_valid_classification_obj(obj: Dict[str, Any]) -> bool:
    """JSON 객체가 우리가 기대하는 분류 필드를 충분히 갖는지 확인."""
    if not isinstance(obj, dict):
        return False
    category = str(obj.get("category") or "").strip()
    if category not in ("업무지시", "비업무"):
        return False
    confidence = obj.get("confidence")
    if confidence is None:
        return False
    try:
        c = float(confidence)
        if not (0.0 <= c <= 1.0):
            return False
    except (TypeError, ValueError):
        return False
    return True


def _obj_to_result(
    obj: Dict[str, Any], text: str, metadata: Optional[Dict[str, Any]]
) -> ClassificationResult:
    category = str(obj.get("category") or "").strip() or "비업무"
    reason = str(obj.get("reason") or "").strip()
    if not reason:
        reason = f"'{category}'로 분류됨 (Solar JSON 응답)"

    try:
        confidence = float(obj.get("confidence") or 0.5)
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))

    assignee = str(obj.get("assignee") or "").strip()
    task_description = str(obj.get("task_description") or "").strip()
    due = str(obj.get("due") or "").strip()

    signals: List[str] = []
    if category == "업무지시":
        if assignee:
            signals.append("assignee_mention")
        if task_description:
            signals.append("task_description")
        if due:
            signals.append("due_extract")
    else:
        signals.append("solar_non_work")

    return ClassificationResult(
        category=category,
        reason=reason,
        confidence=round(confidence, 2),
        signals=signals,
        assignee=assignee,
        task_description=task_description,
        due=due,
    )


# ------------------------------------------------------------------
# 자연어 폴백 파싱
# ------------------------------------------------------------------

def _parse_natural_language(
    reply: str, text: str
) -> Optional[ClassificationResult]:
    """JSON을 받지 못했을 때 자연어 응답에서 분류 결과를 추측한다.

    Solar가 JSON 대신 일반 문장으로 답했다면, 문장 안에서 category와
    대략적인 신호를 찾아 ClassificationResult를 만든다.
    추출 정보(assignee/내용/기한)는 이 단계에서 정확히 얻기 어려우므로
    비우고, 뒤따르는 extractor/bot 로직이 기존대로 동작하게 둔다.
    """
    lowered = reply.lower()
    text_lower = text.lower()

    # category 판정
    if "업무지시" in reply or "업무 지시" in reply or "업무지시" in lowered:
        category = "업무지시"
    elif "비업무" in reply or "비 업무" in lowered or "non-work" in lowered or "not a work" in lowered:
        category = "비업무"
    else:
        # 문장을 보고 대략 추정: 작업동사·결과물 패턴이 있으면 업무지시 쪽
        if _has_work_vibes(text_lower):
            category = "업무지시"
        else:
            category = "비업무"

    # reason
    reason = reply.strip()
    if len(reason) > 180:
        reason = reason[:180] + "…"

    confidence = 0.55  # 자연어 폴백이므로 기본값

    return ClassificationResult(
        category=category,
        reason=reason,
        confidence=round(confidence, 2),
        signals=["solar_natural_language_fallback"],
        assignee="",
        task_description="",
        due="",
    )


def _has_work_vibes(text: str) -> bool:
    """간단 작업 지시/결과물 신호 유무로 업무 vibe 추정."""
    work_hits = ["작성", "보내", "전달", "확인", "보고", "정리", "처리", "준비", "만들", "수정", "검토", "올려", "공유", "회신", "답장", "진행", "완료", "업데이트", "반영", "작업", "보고서", "이메일", "견적", "자료", "파일", "문서", "시트", "발표자료", "기획서", "회의록"]
    return any(hit in text for hit in work_hits)
