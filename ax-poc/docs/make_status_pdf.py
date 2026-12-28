#!/usr/bin/env python3
"""프로젝트 현황판 PDF 생성 (fpdf2 + 한글 폰트)."""

from fpdf import FPDF

KOREAN_FONT = "/System/Library/Fonts/Supplemental/NotoSansGothic-Regular.ttf"


class StatusPDF(FPDF):
    def header(self):
        pass

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_font("NotoSansGothic", "", KOREAN_FONT)
        self.add_font("NotoSansGothic", "B", KOREAN_FONT)

    def footer(self):
        self.set_y(-15)
        self.set_font("NotoSansGothic", "I", 8)
        self.cell(0, 10, f"페이지 {self.page_no()}", align="C")


def add_topic_page(pdf, number, title, subtitle=""):
    """주제 페이지: 큰 숫자 + 제목."""
    pdf.add_page()
    pdf.ln(40)
    pdf.set_font("NotoSansGothic", "B", 120)
    pdf.set_text_color(200, 200, 200)
    pdf.cell(0, 60, str(number), align="C")
    pdf.ln(10)
    pdf.set_font("NotoSansGothic", "B", 28)
    pdf.set_text_color(40, 40, 40)
    pdf.multi_cell(0, 12, title, align="C")
    if subtitle:
        pdf.ln(6)
        pdf.set_font("NotoSansGothic", "", 14)
        pdf.set_text_color(100, 100, 100)
        pdf.multi_cell(0, 8, subtitle, align="C")


def add_section(pdf, title, body_lines):
    """섹션: 제목 + 본문 줄들."""
    pdf.set_font("NotoSansGothic", "B", 16)
    pdf.set_text_color(30, 60, 120)
    pdf.cell(0, 10, title, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("NotoSansGothic", "", 11)
    pdf.set_text_color(40, 40, 40)
    for line in body_lines:
        pdf.multi_cell(0, 6.5, line)
        pdf.ln(1.5)
    pdf.ln(4)


def build():
    pdf = StatusPDF()
    pdf.set_auto_page_break(True, 18)

    # ---- 주제 페이지 (1) ----
    add_topic_page(
        pdf,
        1,
        "업무 메신저(Slack) 기반\n업무 누락 탐지 AI 서비스",
        "POC 진행 현황판",
    )

    # ---- 현재 해결 중인 과제 ----
    add_section(
        pdf,
        "1. 현재 해결 중인 과제",
        [
            "슬랙 단일 채널(3명 이상, DM 제외)에서 오가는 대화를 실시간으로 받아,",
            "업무 지시와 단순 채팅(잡담·질문)을 자동으로 구분하고,",
            "업무 지시로 판단되면 담당자·기한·업무 내용을 추출해 사원별 현황에 반영하며,",
            "기한 임박·미완료·담당자 미확인 건에 대해 자동 팔로우업(리마인드)을 보내는 서비스.",
            "",
            "카톡은 현재 실시간 수신 봇이 불가하여 이번 범위에서 배제하고,",
            "슬랙 단일 채널만 대상으로 한다.",
        ],
    )

    # ---- 현재 상태와 목표 ----
    add_section(
        pdf,
        "2. 현재 상태",
        [
            "■ 완료된 것",
            "  - 1~5단계 AI 구현(분류·추출·오케스트레이션) 및 5종 검토 모두 PASS",
            "  - 분류 에이전트: classifier.py + llm_responder.py(Mock) + test_classifier.py(10/10)",
            "  - 추출 에이전트: extractor.py + test_extractor.py(9/9)",
            "    (보완: 앞잡담 삭제, 마감 뉘앙스 보존, trailing 이모티콘 제거 반영)",
            "  - 대표 에이전트 오케스트레이션: orchestrator.py + test_orchestrator.py(7/7)",
            "  - 검토 에이전트: 1단계/제약/AI입력/POC범위/2단계/3단계/4단계 검토",
            "  - PRD 작성 완료 (PRD.md)",
            "  - POC 실무 문서 작성 완료 (POC_실무문서.md)",
            "",
            "■ 실제 Slack 연동 시험 단계",
            "  - Slack 앱 생성됨 (A0CUB5WEAR5), Socket Mode 활성화됨",
            "  - Bot Token(xoxb-...) 확보됨",
            "  - App Token 발급 시도 → invalid_auth 오류 발생 (표준 xapp-... 형식/connections:write scope 필요)",
            "",
            "■ 목표",
            "  - App Token 정상 발급/설정 후 봇 실행 → 채널 메시지 수신→처리→팔로우업 발송까지 실제 동작 확인",
            "  - 이후 실제 채널 데이터로 오류율 측정 체계 확보",
        ],
    )

    # ---- 로드맵 ----
    add_section(
        pdf,
        "3. 로드맵 (Option 1 → 3 → 2 → 4 → 5)",
        [
            "Option 1. 실제 Slack 연동",
            "  - App Token(xapp-..., connections:write) 발급/설정 → bot.py 실행 →",
            "    채널에 테스트 메시지(업무지시 8:잡담 2) 전송 → 수신→분류→추출→팔로우업(DM/채널) 실제 발송 확인",
            "",
            "Option 3. 실제 오류율 측정 준비",
            "  - 대상 채널 실제 메시지 샘플 수집 → 사람 라벨링(금표준) →",
            "    모델 결과 비교 → 과탐지율/누락율/담당자 정확도/내용·기한 추출 정확도 지표 산출",
            "",
            "Option 2. LLM 연동",
            "  - 실제 LLM API 연결 시 llm_responder.py에 RealLLMResponder 추가 (현재는 Mock)",
            "",
            "Option 4. 이후 기능 확장",
            "  - 다중 채널, 실제 팔로우업 스케줄링·기한 환산, 현황판 연동, 스레드/맥락 강화 등",
            "",
            "Option 5. 프로젝트 마무리",
        ],
    )

    # ---- 막힌 것과 도움이 필요한 것 ----
    add_section(
        pdf,
        "4. 막힌 것과 도움이 필요한 것",
        [
            "■ 현재 막힌 것",
            "  - App Token 발급 시 invalid_auth 오류",
            "    → 표준 xapp-... 형식/App-Level Token + connections:write scope 필요",
            "",
            "■ 도움이 필요한 것",
            "  - Slack 앱 → Basic Information → App-Level Tokens → Generate Token 진행 가능 여부",
            "  - 발급 후 봇 재실행 검토",
            "",
            "■ 아직 확정 안 된 것 (문서상 미정 항목)",
            "  - 대상 테스트 채널 확정 (어느 채널? public/private? 8:2 실제 확인)",
            "  - 팔로우업 실제 발송·스케줄링 시점",
            "  - 기한 실제 일시 환산 시점",
            "  - 현황판 시스템/인터페이스 확정",
            "  - 오류율 측정용 샘플 기간·라벨링 인원·목표 수치",
        ],
    )

    # ---- 결과물 링크 ----
    add_section(
        pdf,
        "5. 결과물 링크",
        [
            "■ 프로젝트 폴더",
            "  /Users/js/Downloads/금천 AX컨설텅 계약과정 자료/chat-ai/",
            "",
            "■ 파일",
            "  - PRD.md                        : 요구사항·범위·오류율 정의",
            "  - POC_실무문서.md              : 구성·흐름·테스트·연동 준비",
            "  - agent/classifier.py          : 분류 에이전트",
            "  - agent/llm_responder.py       : MockResponder (규칙 기반)",
            "  - agent/extractor.py           : 추출 에이전트",
            "  - agent/orchestrator.py        : 대표 에이전트 오케스트레이션",
            "  - agent/bot.py                 : Slack 봇 (Socket Mode)",
            "  - agent/reviewer.py           : 검토 에이전트 (5종 검토)",
            "  - agent/test_classifier.py     : 분류 시험 (10/10)",
            "  - agent/test_extractor.py      : 추출 시험 (9/9)",
            "  - agent/test_orchestrator.py   : 오케스트레이션 시험 (7/7)",
            "",
            "■ 검토 결과",
            "  - 5종 검토(1단계/제약/AI입력/POC범위/2~4단계) 모두 PASS",
            "  - 스모크/시험: 분류 10/10, 추출 9/9, 오케스트레이션 7/7",
        ],
    )

    # ---- 에이전트 사용 명시 ----
    pdf.add_page()
    pdf.ln(30)
    pdf.set_font("NotoSansGothic", "B", 20)
    pdf.set_text_color(30, 60, 120)
    pdf.cell(0, 12, "에이전트 사용 명시", align="C")
    pdf.ln(14)
    pdf.set_font("NotoSansGothic", "", 12)
    pdf.set_text_color(40, 40, 40)
    pdf.multi_cell(
        0,
        7,
        "본 현황판은 AI 에이전트(Solar)가 프로젝트 요구사항을 받아\n"
        "단계별로 구현·검토·정리하여 작성하였다.\n\n"
        "수행 역할:\n"
        "  - 단계별 구현(분류·추출·오케스트레이션·봇 코드)\n"
        "  - 단계별 검토 에이전트 운영(5종 검토, 모두 PASS)\n"
        "  - PRD·POC 실무 문서·현황판 작성\n\n"
        "작성 시점: 2026-12-23 (POC 진행 중, 실제 Slack 연동 시험 단계)",
        align="C",
    )

    return pdf


if __name__ == "__main__":
    pdf = build()
    out_path = "프로젝트_현황판_POC.pdf"
    pdf.output(out_path)
    print(f"생성 완료: {out_path} (페이지 수: {pdf.page_no()})")
