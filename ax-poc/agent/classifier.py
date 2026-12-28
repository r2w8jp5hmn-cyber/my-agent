"""분류 에이전트 (Classifier).

Messenger 이벤트(MessageEvent)를 받아 업무지시 / 비업무 로 분류한다.
LLMResponder 인터페이스(llm_responder.py)를 통해 LLM 또는 규칙 기반으로 분류한다.

POC 최소 기능:
- 2분류: 업무지시 / 비업무 (질문은 비업무로 통합)
- 분류 결과: category, reason, confidence, signals
- 입력: text, sender, ts, channel, mentions, context(직전 맥락), thread(스레드 부모)
- DM 배제 가정: 채널 이벤트를 전제로 설계 (DM은 이번 범위 밖)
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional

from llm_responder import ClassificationResult, LLMResponder


# ---------------------------------------------------------------------------
# 분류 입력 모델 (MessageEvent 기반)
# ---------------------------------------------------------------------------

class ClassifyInput:
    """분류 에이전트에 넘길 메시지 이벤트 입력.

    Slack Events API 메시지의 핵심 필드 + 분류에 도움 되는 부가 정보를 담는다.
    """

    def __init__(
        self,
        text: str,
        sender: Optional[Dict[str, Any]] = None,
        ts: Optional[str] = None,
        channel: Optional[Dict[str, Any]] = None,
        mentions: Optional[List[Dict[str, Any]]] = None,
        context: Optional[List[Dict[str, Any]]] = None,
        thread_parent: Optional[Dict[str, Any]] = None,
        is_dm: bool = False,
    ):
        self.text = text
        self.sender = sender or {}             # {"user_id": ..., "user_name": ...}
        self.ts = ts
        self.channel = channel or {}          # {"channel_id": ..., "channel_name": ...}
        self.mentions = mentions or []        # [{"user_id": ..., "user_name": ...}, ...]
        self.context = context or []          # 직전 맥락 메시지 리스트 [{text, sender, ts}, ...]
        self.thread_parent = thread_parent    # 스레드면 부모 메시지 dict
        self.is_dm = is_dm                    # DM 여부 (이번 범위에서는 False 전제)


# ---------------------------------------------------------------------------
# 분류 에이전트
# ---------------------------------------------------------------------------

class Classifier:
    """메시지 이벤트를 업무지시 / 비업무 로 분류하는 에이전트.

    llm_responder.LLMResponder 구현체를 받아 사용하며, POC에서는
    MockResponder(규칙 기반)로 credential 없이 돌릴 수 있다.
    """

    def __init__(self, responder: LLMResponder):
        self.responder = responder

    def classify(self, inp: ClassifyInput) -> ClassificationResult:
        """입력 이벤트를 분류해 결과를 반환한다.

        DM(is_dm=True)은 이번 POC 범위에서 처리하지 않고 비업무로 본다.
        (DM 배제 원칙: 3명 이상 참여 채널만 대상)
        """
        # DM 배제 처리
        if inp.is_dm:
            return ClassificationResult(
                category="비업무",
                reason="DM(1:1 대화)은 이번 POC 범위에서 제외(3명 이상 참여 채널만 대상)하므로 비업무로 처리",
                confidence=0.9,
                signals=["DM_제외"],
            )

        # 분류 메타데이터 구성: 텍스트 + 부가 정보
        metadata: Dict[str, Any] = {
            "mentions": inp.mentions,
            "sender": inp.sender,
            "channel": inp.channel,
        }

        # 스레드 부모 텍스트가 있으면 분류 판단에 활용 (맥락 재료)
        if inp.thread_parent and isinstance(inp.thread_parent, dict):
            parent_text = inp.thread_parent.get("text", "")
            if parent_text:
                # 부모 텍스트를 맥락 신호로 메타데이터에 추가 (추후 LLM 확장 시 활용)
                metadata["thread_parent_text"] = parent_text

        # 직전 맥락이 있으면 텍스트 앞에 맥락 요약 형태로 붙여서 판단 재료로 활용
        if inp.context:
            ctx_texts = [m.get("text", "") for m in inp.context if isinstance(m, dict)]
            ctx_summary = " | ".join(ctx_texts[-3:])  # 최근 3건
            if ctx_summary:
                metadata["context_summary"] = ctx_summary

        return self.responder.respond(inp.text, metadata=metadata)

    def classify_batch(self, inputs: List[ClassifyInput]) -> List[ClassificationResult]:
        """여러 입력을 일괄 분류한다."""
        return [self.classify(inp) for inp in inputs]
