# game/index.html 검수 기록

## 작업 1 — 레이아웃과 화면 구성

| 기준 | 내용 | 결과 | 이유 |
|------|------|------|------|
| ① | 페이지 제목 "짝 맞추기 게임"이 보인다 | ✅ 맞음 | `<h1>짝 맞추기 게임</h1>`이 body 첫 자식에 있음 |
| ② | 상태 표시줄 "이동: 0회", "짝: 0/8"이 보인다 | ✅ 맞음 | `<div class="status">` 안에 `<span>이동: <strong id="moves">0</strong>회</span>`와 `<span>짝: <strong id="pairs">0</strong>/8</span>`가 있음. 스크립트 초기화 후 DOM에 표시됨 |
| ③ | 4×4 카드 16장이 격자 형태로 보인다 | ✅ 맞음 | `.board`에 `grid-template-columns: repeat(4, 1fr)` 적용. 스크립트 `render()`가 EMOJIS 8종 × 2 = 16장을 `board`에 appendChild 함. `reset()` 호출로 페이지 로드 시 실행됨 |
| ④ | 아래쪽에 "다시 시작" 버튼이 보인다 | ✅ 맞음 | `<button class="btn" id="restartBtn">다시 시작</button>`이 `.board` 아래 `.btn` 스타일로 배치됨 |
