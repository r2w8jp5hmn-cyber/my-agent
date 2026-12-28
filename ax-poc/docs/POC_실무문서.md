# 업무 메신저 업무 누락 탐지 AI — POC 실무 문서

## 1. POC 범위 (현재)

- **수신**: 슬랙 Events API, 봇이 초대된 **단일 채널(3명 이상)** 메시지 이벤트만.
  DM(1:1) 제외, 카톡 제외.
- **분류**: 업무지시 / 비업무(잡담·질문 통합) 2분류.
- **추출**: 업무지시 메시지만 태스크로 추출.
  - assignee: 멘션(@) 우선, 멘션 없으면 "미지정" + 확신도 낮음
  - due: 기한 표현 텍스트 그대로 보존
  - task_description: 메시지 원문 핵심 구절 보존(멘션 제거, 업무 문장 우선, 잡담/이모티콘 정리)
  - 필드별 confidence, source_ref
- **팔로우업 결정**: Task 기반으로 mode(dm/channel)·target·메시지 결정.
  실제 발송·스케줄링은 POC 이후/별도 연동. POC에서는 "결정"까지.
- **채널 밖 업무**(DM 등)는 반영 X (범위 밖).

## 2. 채널 성격 (가정)

- 테스트 채널: 업무:잡담 ≈ 8:2 예상
- 이 환경이면 과탐지보다 누락에 더 민감할 수 있음
- 그래도 "과탐지 경계로 시작" 전략 유지, 애매 케이스는 사람 확인/보수 처리

## 3. 구성 요소 (현재 구현)

### 3.1 대표 에이전트 (Orchestrator) — agent/orchestrator.py
- 메시지(ClassifyInput) → Classifier.classify → Extractor.extract_task → FollowupDecision → 결과 종합
- handle_message: 단일 메시지 처리, handle_batch: 일괄 처리
- 반환: input/classify/task/followup 스냅샷

### 3.2 분류 에이전트 — agent/classifier.py
- ClassifyInput, Classifier(classify, classify_batch)
- LLMResponder 인터페이스(llm_responder) 사용, POC는 MockResponder(규칙 기반)
- DM(is_dm=True)은 범위 밖 처리(비업무/제외)

### 3.3 LLM 응답 추상 — agent/llm_responder.py
- LLMResponder 인터페이스, ClassificationResult
- MockResponder: 규칙 기반 classify_rule_based (credential 없이 동작)
- RealLLMResponder: 미구현(추후 LLM 연결 시)

### 3.4 추출 에이전트 — agent/extractor.py
- Task, FollowupDecision, extract_task, classify_task
- _extract_assigned_from_mentions, _extract_due_text, _extract_task_description(_clean_task_text, _is_trailing_chit_chat, _strip_trailing_emoticon, _TIME_DUE_MARKERS)
- 업무 문장 뒤 마감 뉘앙스 보존, 앞잡담 삭제, trailing 이모티콘 제거

### 3.5 시험
- agent/test_classifier.py (10건, 10/10)
- agent/test_extractor.py (9건, 9/9)
- agent/test_orchestrator.py (7건, 7/7)

## 4. 데이터 흐름 (엔드투엔드, Mock 기준)

1. 메시지 입력 (ClassifyInput 생성: text, sender, ts, channel, mentions, is_dm, context, thread_parent)
2. Classifier.classify(inp) → ClassificationResult(category, reason, confidence, signals)
3. 분류가 업무지시이면 Extractor.extract_task(cr, inp) → Task(assignee, due, task_description, confidence, source_ref, is_dm_excluded)
   - 비업무/DM이면 빈 태스크 또는 is_dm_excluded Task
4. FollowupDecision(task, channel_info) → mode(dm/channel), target, message_template
5. 결과 종합 (orchestrator.handle_message 반환)

## 5. 테스트 방안 (POC 오류율 측정 준비)

### 5.1 Mock 시험 (현재)
- test_classifier.py, test_extractor.py, test_orchestrator.py
- 정해진 샘플 메시지들로 분류·추출·팔로우업 결정 확인
- 정상 동작 확인용 (오류율 측정 대용 아님)

### 5.2 실제 오류율 측정 (POC 채널 대상, 권장 절차)

1. **샘플 수집**
   - POC 대상 채널의 일정 기간(예: 1~2주) 메시지 수집
   - 익명화/민감정보 처리
2. **사람 라벨링(금표준)**
   - 각 메시지: 업무지시 여부, 담당자(있으면), 기한(있으면), 업무내용(있으면)
   - 복수 인원 크로스체크/합의로 라벨 품질 확보
3. **모델 실행 & 비교**
   - 각 메시지에 대해 classifier.classify + extractor.extract_task 실행
   - 라벨과 결과 비교
4. **지표 산출**
   - 과탐지율 = (비업무인데 업무지시 분류) / (전체 비업무)
   - 누락율 = (업무지시인데 비업무 분류) / (전체 업무지시)
   - 담당자 정확도 = (담당자 정확 추출) / (담당자 있는 업무지시)
     - 멘션 없는 건 "미지정"으로 둔 것을 오지정으로 칠지 별도 정의
   - 내용/기한 정확도 = (정확히 보존) / (필드 있는 업무지시)
5. **해석**
   - 8:2 채널이면 과탐지보다 누락에 더 민감할 수 있음
   - 과탐지 경계 전략 유지, 애매 케이스 처리 확인
   - 수치 목표는 샘플 규모·채널 특성 따라 조정

## 6. 오류율 목표 (tentative, POC 단계)

POC에서는 "중대 결함 없고 측정 체계 확보"를 1차 성공 기준으로 하되,
아래처럼 tentative 목표를 두고 실제 데이터로 검토.

- 과탐지율: 가능한 낮게 (예: tentative 상한 설정 후 검토)
- 누락율: 업무 지시에 민감하므로 낮은 수준 목표 ( tentative )
- 담당자 정확도: 멘션 있는 건 높은 정확도, 멘션 없는 건 "미지정" 처리 방침 명확화
- 내용/기한 추출: 핵심 구절 보존 기준 만족

※ 실제 목표와 임계값은 채널 데이터·라벨 품질·샘플 규모 보고 조정.

## 7. 담당자 특정 모호 처리 (POC)

- 멘션(@) 있음 → 담당자 특정, 확신도 높음(0.85 전후, 단일 멘션 기준)
- 멘션 여러 개 → 첫 멘션 우선 추정, 확신도 중간(0.6)
- 멘션 없음 → assignee="미지정", 확신도 낮음(0.1)
- 팔로우업:
  - 담당자 있음 → dm 대상
  - 미지정 → channel 대상 ("담당자 확인 필요" 게시)
- POC에서는 자동 할당 오류 방지 위해 미지정 건 사람 확인 기조 유지

## 8. 실제 Slack 연동 준비 사항 (POC 이후/병행 준비)

- 내 Slack 워크스페이스 (없으면 무료 생성)
- Slack 앱 + 봇 생성 → Bot Token(xoxb-), Signing Secret 발급
- Events API 엔드포인트:
  - 옵션 A: ngrok 등 터널로 로컬 서버 공개 URL → webhook URL 등록
  - 옵션 B: Socket Mode (공개 URL 불필요, WebSocket 직접 연결)
- 필요 scope: public 채널이면 channels:history, private면 groups:history, channels:read 등
- 봇을 대상 채널에 초대
- credential은 환경변수/설정 파일로 관리 (코드·로그 직접 포함 금지)
- 현재 환경: Python 3.9.6 + urllib 사용 가능, requests 없음 → Slack API 호출 시 urllib로 구현하거나 requests 설치

## 9. LLM 연동 준비 사항 (POC 이후/병행 준비)

- 실제 LLM API 키 확보 (OpenAI/Anthropic/기타)
- llm_responder.py에 RealLLMResponder 구현 추가 (현재는 MockResponder로 동작)
- 분류·추출에 LLM 활용 시 규칙 기반과 조합 또는 대체 검토

## 10. 현황판 연동 (POC 이후)

- 현황판 시스템 인터페이스 확정 (기존 대시보드/DB/시트 등, 또는 신규)
- 태스크 등록/중복 확인/업데이트/상태 변경 경로
- 사원명 → 현황판 식별자 매핑 (필요시)
- 중복 태스크 처리(동일 업무 중복 등록 방지)

## 11. 남은 준비/미확정 항목

- 실제 슬랙 워크스페이스·앱·봇·credential (보유 여부 확인 필요)
- 실제 연동 방식 선택 (ngrok vs Socket Mode)
- 대상 채널 확정 (어느 채널? public/private? 8:2 맞는지 실제 확인)
- 팔로우업 실제 발송·스케줄링 연동 시점
- 기한 실제 일시 환산 시점
- 현황판 시스템/인터페이스 확정
- LLM API 선택·키 (추후)
- 오류율 측정용 샘플 기간·라벨링 인원·목표 수치 (실제 데이터로 결정)

## 12. 문서 파일 목록

- PRD.md — 요구사항/범위/오류율 정의
- POC 실무 문서 (본 문서)
- step1-agreement.md — 1단계 연동·인터페이스 확정
- constraints-review.md — 제약 검토
- ai-input-design.md — AI 입력 설계
- poc-scope-review.md — POC 범위 검토
- agent/ — 구현/시험/검토
