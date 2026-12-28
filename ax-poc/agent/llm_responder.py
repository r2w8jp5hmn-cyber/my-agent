"""LLM 응답 추상 레이어 + 규칙 기반 MockResponder.

실제 LLM API가 연결되면 RealLLMResponder를 쓰고, 연결되지 않으면
RuleBasedResponder(규칙 기반 분류)가 fallback로 동작한다.
POC에서는 credential 없이도 RuleBasedResponder로 분류 시험을 할 수 있다.

분류 결과 구조:
    ClassificationResult.category  : "업무지시" | "비업무"
    ClassificationResult.reason    : 판단 근거 (자연어)
    ClassificationResult.confidence: 0~1 사이의 확신도
    ClassificationResult.signals   : 판정에 사용된 신호 목록 (선택적)
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------------------
# 분류 결과
# ---------------------------------------------------------------------------

@dataclass
class ClassificationResult:
    """분류 한 건의 결과."""

    category: str                # "업무지시" | "비업무"
    reason: str                  # 판단 근거 (자연어)
    confidence: float            # 0~1
    signals: List[str] = field(default_factory=list)  # 판정에 사용된 신호
    assignee: Optional[str] = None            # 추출된 담당자 user_id (Solar 사전 추출 시)
    task_description: Optional[str] = None   # 추출된 업무 내용 (Solar 사전 추출 시)
    due: Optional[str] = None                 # 추출된 기한 표현 (Solar 사전 추출 시)


# ---------------------------------------------------------------------------
# LLM 응답 인터페이스
# ---------------------------------------------------------------------------

class LLMResponder:
    """분류를 위한 응답을 제공하는 추상 인터페이스.

    실제 LLM 호출 구현(RealLLMResponder)과 규칙 기반 구현(RuleBasedResponder)을
    같은 인터페이스로 교체할 수 있게 한다.
    """

    def respond(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> ClassificationResult:
        """텍스트와 부가 메타데이터(수신자, 멘션, 맥락 등)를 받아 분류 결과를 반환한다."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 규칙 기반 responder (POC에서 credential 없이 사용)
# ---------------------------------------------------------------------------

# 업무 지시 신호 추출에 쓰는 패턴
_WORK_VERBS = [
    "작성해", "작성해줘", "작성해주세요", "써줘", "써주세요",
    "보내", "보내줘", "보내주세요", "전달해", "전달해주세요",
    "확인해", "확인해줘", "확인해주세요", "체크해", "체크해주세요",
    "보고해", "보고해주세요", "알려줘", "알려주세요",
    "정리해", "정리해주세요", "요약해", "요약해주세요",
    "처리해", "처리해주세요", "처리해줘",
    "준비해", "준비해주세요", "만들어", "만들어줘", "만들어주세요",
    "수정해", "수정해주세요", "검토해", "검토해주세요",
    "올려", "올려줘", "올려주세요", "공유해", "공유해주세요",
    "회신해", "회신해주세요", "답장해", "답장해주세요",
    "진행해", "진행해주세요", "완료해", "완료해주세요",
    "업데이트해", "업데이트해주세요", "반영해", "반영해주세요",
    "작업해", "작업해줘", "작업해주세요",
    "산출물", "결과물", "문서", "파일", "자료",
]

_RESULT_NODES = [
    "보고서", "이메일", "견적", "자료", "파일", "수정본", "안건",
    "문서", "시트", "스프레드시트", "PPT", "발표자료", "기획서",
    "회의록", "결과", "산출물", "결과물",
]

_DUE_PATTERNS = [
    "까지", "내까지", "중으로", "내에", "이내에",
    "금요일까지", " 월요일까지", "오늘까지", "오늘 중",
    "오후", "오전", "까지 해주세요", "까지 해줘",
]

_INQUIRY_COMPLETION = [
    "어떻게 됐", "됐어", "완료됐", "진행 상황", "상황 어때",
    "현재", "진행돼", "진행 상태", "현황",
]

# 완료 신호: 실제 업무 완료 알림 ("~완료했습니다", "~끝났어요" 등)
_COMPLETION_SIGNALS = [
    "완료했", "완료했어", "완료됐습니다", "완료되었",
    "끝났", "끝났어", "끝났습니다",
    "처리했", "처리했어", "처리했습니다",
    "다 했", "다 했어", "다 했습니다",
    "마무리", "마무리했",
]


def _extract_signals(text: str) -> List[str]:
    """텍스트에서 분류 신호 목록을 추출한다."""
    t = text.strip()
    signals: List[str] = []

    # (1) 작업 동사/처리 지시 신호
    for verb in _WORK_VERBS:
        if verb in t:
            signals.append("작업지시_동사")
            break

    # (2) 결과물/산출물 언급
    for node in _RESULT_NODES:
        if node in t:
            signals.append("결과물_언급")
            break

    # (3) 기한 표현
    for pat in _DUE_PATTERNS:
        if pat in t:
            signals.append("기한_표현")
            break

    # (4) 완료/진행 확인 질문 (업무 맥락에 가까움)
    for pat in _INQUIRY_COMPLETION:
        if pat in t:
            signals.append("완료확인_질문")
            break

    return signals


def _non_work_signals(text: str) -> List[str]:
    """비업무로 볼 수 있는 신호."""
    t = text.strip()
    signals: List[str] = []

    # 인사/안부 계열
    if any(p in t for p in ["안녕하세요", "하이", "ㅎㅇ", "반가워", "수고", "고생", " ㅎㅎ", "ㅋㅋ", "^^", "ㅋㅋ"]):
        signals.append("인사_안부")

    # 잡담성 질문 (식사/날씨/취미/주말 등)
    if any(p in t for p in ["점심", "저녁", "뭐 먹어", "메뉴", "날씨", "주말에", "주말", "취미", "영화", "드라마"]):
        signals.append("잡담성_질문")

    # 짧은 반응/이모티콘 위주
    if len(t) <= 8 and any(c in t for c in ["ㅋㅋ", "ㅎㅎ", "^^", "ㅜ", "ㅠ", "!", "?", "?"]):
        signals.append("짧은반응")

    return signals


def classify_rule_based(text: str, metadata: Optional[Dict[str, Any]] = None) -> ClassificationResult:
    """규칙 기반으로 텍스트를 업무지시 / 비업무 로 분류한다.

    판정 로직:
    - 작업지시_동사 OR 결과물_언급 OR 기한_표현 OR 완료확인_질문 중 하나라도 감지되면
      업무지시 후보로 본다.
    - 인사_안부 / 잡담성_질문 / 짧은반응 신호가 있고, 업무 신호가 없으면 비업무로 본다.
    - 양쪽 신호가 섞이면 업무 신호 우선, 단 확신도는 낮게 조정한다.
    """
    work_signals = _extract_signals(text)
    non_work_signals = _non_work_signals(text)

    # 멘션이 있으면 업무 지시 가능성을 높이는 보조 신호
    has_mention = False
    if metadata:
        mentions = metadata.get("mentions") or []
        has_mention = isinstance(mentions, list) and len(mentions) > 0

    if work_signals:
        # 업무 신호가 있을 때
        if non_work_signals:
            # 둘 다 있으면 업무 우선, 단 확신도 낮춤
            category = "업무지시"
            reason = (
                f"작업지시/결과물/기한/완료확인 신호({', '.join(work_signals)})와 "
                f"비업무 신호({', '.join(non_work_signals)})가 함께 있어 업무지시 가능성으로 판단, "
                "단 혼재 상황이라 확신도를 낮게 봄"
            )
            confidence = 0.55 + 0.1 * min(len(work_signals), 3)
            if has_mention:
                confidence += 0.1
            confidence = min(confidence, 0.8)
            signals = work_signals + non_work_signals
        else:
            # 업무 신호만
            category = "업무지시"
            reason = f"작업지시/결과물/기한/완료확인 신호({', '.join(work_signals)})가 감지되어 업무지시로 판단"
            confidence = 0.6 + 0.1 * min(len(work_signals), 3)
            if has_mention:
                confidence += 0.1
            confidence = min(confidence, 0.9)
            signals = work_signals
    else:
        # 업무 신호가 없을 때
        if non_work_signals:
            category = "비업무"
            reason = f"비업무 신호({', '.join(non_work_signals)})가 있고 작업지시/결과물/기한/완료확인 신호가 없어 비업무로 판단"
            confidence = 0.5 + 0.1 * min(len(non_work_signals), 2)
            confidence = min(confidence, 0.8)
            signals = non_work_signals
        else:
            # 어느 쪽도 뚜렷한 신호 없음 → 비업무로 보수적으로
            category = "비업무"
            reason = "뚜렷한 작업지시/결과물/기한/완료확인 신호가 없어 비업무로 보수적으로 판단"
            confidence = 0.4
            signals = []

    return ClassificationResult(
        category=category,
        reason=reason,
        confidence=round(confidence, 2),
        signals=signals,
    )


# ---------------------------------------------------------------------------
# MockResponder: 테스트/프로토타입용
# ---------------------------------------------------------------------------

class MockResponder(LLMResponder):
    """POC에서 실제 LLM 없이 규칙 기반으로 분류를 수행하는 responder.

    credential 없이도 classify 시험을 할 수 있게 한다.
    """

    def __init__(self, rule_based: bool = True):
        self.rule_based = rule_based

    def respond(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> ClassificationResult:
        if self.rule_based:
            return classify_rule_based(text, metadata)
        # rule_based=False일 때는 추후 리얼 LLM 호출 지점으로 확장
        return classify_rule_based(text, metadata)


# ---------------------------------------------------------------------------
# 응답자 선택 헬퍼
# ---------------------------------------------------------------------------

def make_responder(use_real_llm: bool = False, api_key: Optional[str] = None) -> LLMResponder:
    """설정/환경에 따라 responder를 만든다.

    - use_real_llm=True 이고 api_key가 있으면 RealLLMResponder 사용 (미구현 스텁)
    - 그렇지 않으면 MockResponder(규칙 기반)로 fallback
    """
    if use_real_llm and api_key:
        # 아직 RealLLMResponder 구현은 별도 확장 지점
        raise NotImplementedError("RealLLMResponder는 아직 구현되지 않았습니다. MockResponder를 사용하세요.")
    return MockResponder(rule_based=True)
