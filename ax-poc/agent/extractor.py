"""추출 에이전트 (Extractor).

분류 결과(ClassifyResult)와 메시지 이벤트 입력(ClassifyInput)을 받아
업무 태스크(Task)로 구조화한다.

POC 최소 추출 목표:
- assignee(담당자): 멘션 우선 추출, 멘션 없으면 '미지정' 태깅
- due(기한): 텍스트 그대로 보존 (실제 일시 환산은 추후 확장)
- task_description(업무내용): 메시지 원문 핵심 구절 보존
- 필드별 confidence 제공
- DM(is_dm=True)은 범위 밖 → 추출하지 않거나 빈 태스크로 처리
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional

from llm_responder import ClassificationResult
from classifier import ClassifyInput, Classifier


# ---------------------------------------------------------------------------
# 태스크 출력 모델
# ---------------------------------------------------------------------------

class Task:
    """추출된 업무 태스크.

    POC에서는 아래 필드를 최소한으로 채운다.
    """

    def __init__(
        self,
        assignee: str = "미지정",
        assignee_confidence: float = 0.0,
        due: Optional[str] = None,
        due_confidence: float = 0.0,
        task_description: str = "",
        desc_confidence: float = 0.0,
        source_ref: Optional[Dict[str, Any]] = None,
        is_dm_excluded: bool = False,
        dm_note: str = "",
    ):
        self.assignee = assignee                    # 담당자 이름 또는 "미지정"
        self.assignee_confidence = assignee_confidence  # 0~1
        self.due = due                              # 기한 텍스트 (보존), 없으면 None
        self.due_confidence = due_confidence        # 0~1
        self.task_description = task_description    # 업무 내용 (원문 핵심 구절 보존)
        self.desc_confidence = desc_confidence      # 0~1
        self.source_ref = source_ref or {}          # 원본 메시지 참조 (ts, channel, sender 등)
        self.is_dm_excluded = is_dm_excluded        # DM 배제로 추출 안 했으면 True
        self.dm_note = dm_note


# ---------------------------------------------------------------------------
# 추출 헬퍼 (규칙 기반)
# ---------------------------------------------------------------------------

# 기한 표현 패턴 (텍스트 보존 목적). 앞뒤 문맥을 포함한 구절 추출에도 쓴다.
_DUE_PATTERNS = [
    "까지", "내까지", "중으로", "내에", "이내에",
    "금요일까지", " 월요일까지", "오늘까지", "오늘 중",
    "오후", "오전",
]


def _normalize_mention_name(mention: Dict[str, Any]) -> Optional[str]:
    """멘션 객체에서 사람 식별자(사용자ID 우선)를 추출한다."""
    if not isinstance(mention, dict):
        return None
    # DM 발송을 위해 user_id를 먼저 반환
    uid = mention.get("user_id")
    if isinstance(uid, str) and uid.strip():
        return uid.strip()
    # user_id 없으면 name 계열로 폴백
    for key in ("user_name", "name", "real_name", "display_name"):
        val = mention.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_assigned_from_mentions(mentions: List[Dict[str, Any]]) -> tuple:
    """멘션 목록에서 담당자를 추출한다.

    반환: (assignee_name or None, confidence)
    - 멘션이 여러 개면 첫 번째 멘션을 담당자로 우선 추정 (확신도 중간)
    - 멘션 없으면 (None, 0.0)
    """
    if not mentions:
        return None, 0.0
    names = []
    for m in mentions:
        name = _normalize_mention_name(m)
        if name:
            names.append(name)
    if not names:
        return None, 0.0
    # 첫 번째 멘션 담당자로 추정. 여러 명일 때는 확신도 다소 낮춤
    assignee = names[0]
    confidence = 0.85 if len(names) == 1 else 0.6
    return assignee, confidence


def _extract_due_text(text: str) -> tuple:
    """텍스트에서 기한 표현을 추출한다. (텍스트 보존)

    반환: (due_text or None, confidence)
    - 여러 패턴이 있으면 가장 구체적인 구절 우선
    - 없으면 (None, 0.0)
    """
    t = text.strip()
    if not t:
        return None, 0.0

    # 기한 표현을 포함한 구절을 찾는다: 패턴 앞 10자 + 패턴 + 패턴 뒤 10자 정도
    best_span: Optional[str] = None
    best_len = -1
    t_len = len(t)

    for pat in sorted(_DUE_PATTERNS, key=len, reverse=True):  # 긴 패턴 우선
        idx = t.find(pat)
        if idx == -1:
            continue
        start = max(0, idx - 12)
        end = min(t_len, idx + len(pat) + 12)
        span = t[start:end].strip()
        # 더 구체적인(길고 패턴 포함) 구절을 우선
        if len(span) > best_len and pat in span:
            best_span = span
            best_len = len(span)

    if best_span:
        cleaned = _clean_task_text(best_span)
        return cleaned if cleaned else best_span, 0.7
    return None, 0.0


def _clean_task_text(text: str) -> str:
    """업무 내용 추출 전, 텍스트에서 멘션 등 접두부를 덜어낸다.

    예: "@철수 다음주 월요일까지 이메일 처리해주세요"
        → "다음주 월요일까지 이메일 처리해주세요"
    예: "@영희 @민수 보고서 작성해주세요"
        → "보고서 작성해주세요"
    """
    t = text.strip()
    # Slack 멘션 패턴 제거: <@USERID> 또는 @사용자명
    import re
    t = re.sub(r"^<@[\w]+>\s*", "", t)
    t = re.sub(r"^@\S+\s*", "", t)  # @이름 형태 (간단한 제거)
    # 여러 개의 @멘션이 앞에 붙은 경우 반복 제거
    for _ in range(3):
        t2 = re.sub(r"^@\S+\s+", "", t)
        if t2 == t:
            break
        t = t2
    return t.strip()


def _extract_task_description(text: str) -> str:
    """업무 내용을 원문 핵심 구절로 추출한다. (보존 목적)

    POC에서는 메시지 원문에서 인사/잡담성 앞부분을 덜어내고,
    핵심 업무 구절 + 업무 마감(시간/기한) 관련 후속 문장을 함께 보존한다.
    - 업무 문장 앞에 오는 순수 잡담은 삭제
    - 업무 문장 뒤에 오는 '시간/기한/마감' 뉘앙스 문장은 업무 맥락으로 함께 보존
    - 뒤따르는 순수 잡담(이모티콘 위주 등)은 중단
    멘션 같은 접두부는 _clean_task_text로 덜어낸다.
    """
    import re

    t = _clean_task_text(text)
    if not t:
        return ""

    # 문장 분리 (마침표/물음표/느낌표/틸드 기준)
    raw_sentences = re.split(r"[.?!∼]+", t)
    sentences = [s.strip() for s in raw_sentences if s.strip()]
    if not sentences:
        return t

    # 1) 업무 동사/결과물 포함 문장 인덱스 찾기
    work_indices = [i for i, s in enumerate(sentences) if any(m in s for m in _WORK_MARKER_KEYWORDS)]

    if not work_indices:
        # 업무 문장 없으면 첫 문장(원문) 보존
        return sentences[0]

    # 첫 업무 문장부터 시작
    first_work_idx = work_indices[0]
    selected: list[str] = [sentences[first_work_idx]]

    # 뒤 문장들 중 시간/마감 뉘앙스 문장은 업무 맥락으로 함께 보존
    # (첫 업무 문장 이전 문장은 이미 제외됨 — 잡담이면 삭제)
    for i in range(first_work_idx + 1, len(sentences)):
        s = sentences[i]
        if any(m in s for m in _TIME_DUE_MARKERS):
            selected.append(s)
        else:
            # 잡담성(이모티콘 위주, 매우 짧은 반응, 잡담 키워드)이면 중단
            if _is_trailing_chit_chat(s):
                break
            # 그 외의 애매한 문장은 과도하게 붙이지 않고 중단
            break

    # 각 문장에서 trailing 이모티콘/잡담 꼬리 제거
    cleaned = [_strip_trailing_emoticon(s) for s in selected]
    return ". ".join(cleaned) if cleaned else sentences[first_work_idx]


def _is_trailing_chit_chat(s: str) -> bool:
    """문장이 잡담성 trailing(이모티콘 위주, 매우 짧은 반응, 잡담 키워드)인지 판단한다."""
    if len(s) <= 8 and any(c in s for c in ["ㅎㅎ", "ㅋㅋ", "^^", "ㅜ", "ㅠ", "❤", "😊", "😀", "👏", "👍"]):
        return True
    if any(m in s for m in ["점심", "저녁", "뭐 먹어", "메뉴", "날씨", "주말에", "주말", "취미", "영화", "드라마", "재미", "웃", "시험", "공부"]):
        return True
    return False


def _strip_trailing_emoticon(s: str) -> str:
    """문장 끝의 이모티콘/잡담 꼬리를 제거한다."""
    import re
    return re.sub(r"\s*(ㅎㅎ|ㅋㅋ|^^|ㅜ|ㅠ|❤|😊|😀|👏|👍|\(.*?\))\s*$", "", s).strip()


# 시간/마감 뉘앙스 마커: 업무 문장 뒤에 오는 문장이 업무 맥락(마감/기한/시간)인지 판단
# → '점심 전에 끝내면 좋고요'처럼 업무 마감 시간을 정하는 뉘앙스는 보존 대상
_TIME_DUE_MARKERS = [
    "전에", "까지", "내에", "중에", "안에", "마감", "시간", "시까지",
    "오전", "오후", "아침", "저녁", "몇 시", "언제", "오늘", "내일",
    "금주", "다음주", "이달", "월까지", "화까지", "수까지", "목까지", "금까지",
    "일이내", "중", "안에", "이내", "전까지", "까지요", "까지 해주세요",
    "전에 끝내", "전까지",
]


# 업무 구절 판단에 쓰는 간단 마커 (내용 보존 목적)
_WORK_MARKER_KEYWORDS = [
    "작성", "보내", "전달", "확인", "보고", "정리", "요약",
    "처리", "준비", "만들어", "수정", "검토", "올려", "공유",
    "회신", "답장", "진행", "완료", "업데이트", "반영",
    "보고서", "이메일", "견적", "자료", "파일", "수정본", "안건",
    "문서", "시트", "스프레드시트", "PPT", "발표자료", "기획서",
    "회의록", "결과", "산출물", "결과물",
]


def extract_task(
    classify_result: ClassificationResult,
    inp: ClassifyInput,
) -> Task:
    """분류 결과와 메시지 입력을 받아 Task로 추출한다.

    - 분류가 '비업무'이면 유의미한 Task로 보지 않고 빈 Task(담당자 미지정, 내용 빈값)를 반환한다.
    - DM(is_dm=True)이면 범위 밖이므로 is_dm_excluded=True로 빈 Task 반환.
    """
    # DM 배제
    if inp.is_dm:
        return Task(
            assignee="미지정",
            assignee_confidence=0.0,
            due=None,
            due_confidence=0.0,
            task_description="",
            desc_confidence=0.0,
            source_ref={"ts": inp.ts, "channel": inp.channel, "sender": inp.sender},
            is_dm_excluded=True,
            dm_note="DM(1:1 대화)은 이번 POC 범위에서 제외(3명 이상 참여 채널만 대상)",
        )

    # 비업무 분류면 추출 의미 없음 → 빈 태스크
    if classify_result.category == "비업무":
        return Task(
            assignee="미지정",
            assignee_confidence=0.0,
            due=None,
            due_confidence=0.0,
            task_description="",
            desc_confidence=0.0,
            source_ref={"ts": inp.ts, "channel": inp.channel, "sender": inp.sender},
        )

    # --- 업무지시 분류인 경우만 추출 진행 ---
    text = inp.text.strip()

    # Solar가 사전 추출한 값이 있으면 우선 사용, 없으면 규칙 기반으로 추출
    # 1) 담당자(assignee)
    if classify_result.assignee:
        assignee = classify_result.assignee
        assignee_conf = 0.9
    else:
        assignee, assignee_conf = _extract_assigned_from_mentions(inp.mentions)
        if assignee is None:
            assignee = "미지정"
            assignee_conf = 0.1

    # 2) 기한(due)
    if classify_result.due:
        due_text = classify_result.due
        due_conf = 0.9
    else:
        due_text, due_conf = _extract_due_text(text)

    # 3) 업무내용(task_description)
    if classify_result.task_description:
        desc = classify_result.task_description
        desc_conf = 0.9
    else:
        desc = _extract_task_description(text)
        desc_conf = 0.6 if desc else 0.0

    source_ref = {
        "ts": inp.ts,
        "channel": inp.channel,
        "sender": inp.sender,
        "text": text,
        "mentions": inp.mentions,
    }

    return Task(
        assignee=assignee,
        assignee_confidence=assignee_conf,
        due=due_text,
        due_confidence=due_conf,
        task_description=desc,
        desc_confidence=desc_conf,
        source_ref=source_ref,
    )


# ---------------------------------------------------------------------------
# 팔로우업 결정 헬퍼 (3단계 출력 용도)
# ---------------------------------------------------------------------------

class FollowupDecision:
    """추출된 Task 기반으로 팔로우업 방식을 결정한다. (POC 최소)

    - 담당자 지정됨 → 담당자 DM 리마인드 대상 (실제 발송은 5단계)
    - 담당자 미지정 → 채널 '담당자 확인 필요' 알림 대상 (실제 발송은 5단계)
    """

    def __init__(self, task: Task, channel_info: Optional[Dict[str, Any]] = None):
        self.task = task
        self.channel_info = channel_info or {}

    @property
    def followup_target(self) -> str:
        """팔로우업 대상 식별자 (사용자명/채널명 등)."""
        if self.task.assignee and self.task.assignee != "미지정":
            return self.task.assignee  # 담당자
        return self.channel_info.get("channel_name", "채널")  # 미지정 → 채널

    @property
    def followup_mode(self) -> str:
        """팔로우업 발송 모드: 'dm'(담당자) 또는 'channel'(미지정)."""
        if self.task.assignee and self.task.assignee != "미지정":
            return "dm"  # 담당자 DM
        return "channel"  # 미지정 → 채널

    @property
    def followup_message_template(self) -> str:
        """팔로우업 메시지 템플릿 (실제 발송 시 채움)."""
        if self.task.assignee and self.task.assignee != "미지정":
            return (
                f"[업무 팔로우업] {self.task.assignee}님, "
                f"'{self.task.task_description}' ({self.task.due or '기한 미정'}) "
                f"확인 부탁드립니다."
            )
        # 담당자 미지정 → 채널에 확인 알림
        return (
            f"[업무 확인 요청] 담당자 미지정 업무: '{self.task.task_description}' "
            f"({self.task.due or '기한 미정'}). 담당자 확인 부탁드립니다."
        )
