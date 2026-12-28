#!/bin/bash
# github-publish/gh.sh — GitHub 작업을 curl로 처리 (gh 명령 불필요)
set -euo pipefail

CRED_DIR="$(cd "$(dirname "$0")" && pwd)"
CRED_FILE="$CRED_DIR/.cred"
GITHUB_API="https://api.github.com"

# ── helpers ────────────────────────────────────────────────────────────────
die()  { echo "에러: $*" >&2; exit 1; }
info() { echo "$*"; }

# 토큰 읽기
read_token() {
  if [ -f "$CRED_FILE" ]; then
    grep '^token=' "$CRED_FILE" | cut -d= -f2-
  else
    echo ""
  fi
}

# 토큰이 없으면 중단
require_token() {
  local tok
  tok="$(read_token)"
  if [ -z "$tok" ]; then
    die "토큰을 먼저 저장하세요: bash github-publish/gh.sh save-token <토큰>"
  fi
}

# HTTP 헤더
auth_headers() {
  local tok
  tok="$(read_token)"
  echo -n "-H 'Authorization: token $tok' -H 'Accept: application/vnd.github+json' -H 'X-GitHub-Api-Version: 2022-11-28'"
}

# ── save-token ─────────────────────────────────────────────────────────────
cmd_save_token() {
  local tok="$1"
  if [ -z "$tok" ]; then die "사용법: bash github-publish/gh.sh save-token <토큰>"; fi
  echo "token=$tok" > "$CRED_FILE"
  chmod 600 "$CRED_FILE"
  # 토큰으로 사용자 이름 확인
  local user
  user="$(curl -s -H "Authorization: token $tok" "$GITHUB_API/user" | python3 -c "import sys,json; print(json.load(sys.stdin).get('login','?'))" 2>/dev/null || echo '?')"
  echo "내 GitHub 계정: $user"
}

# ── whoami ──────────────────────────────────────────────────────────────────
cmd_whoami() {
  require_token
  local tok="$(read_token)"
  local user
  user="$(curl -s -H "Authorization: token $tok" "$GITHUB_API/user" | python3 -c "import sys,json; print(json.load(sys.stdin).get('login','?'))" 2>/dev/null || echo '?')"
  echo "내 GitHub 계정: $user"
}

# ── start ────────────────────────────────────────────────────────────────────
cmd_start() {
  require_token
  local tok="$(read_token)"
  local repo_name
  repo_name="$(basename "$(pwd)")"

  # 이미 remote가 있으면
  if git remote get-url origin &>/dev/null; then
    info "이미 origin 원격 저장소가 연결되어 있습니다: $(git remote get-url origin)"
    info "push가 필요하면 git push origin main 을 실행하세요."
    return 0
  fi

  # 저장소 존재 확인
  local exists
  exists="$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: token $tok" "$GITHUB_API/repos/$GITHUB_USER/$repo_name" 2>/dev/null || echo "000")"

  if [ "$exists" = "404" ]; then
    # 저장소 생성
    local full_name
    full_name="$(curl -s -X POST -H "Authorization: token $tok" \
      -H "Accept: application/vnd.github+json" \
      -H "X-GitHub-Api-Version: 2022-11-28" \
      "$GITHUB_API/user/repos" \
      -d "{\"name\":\"$repo_name\",\"private\":false,\"has_issues\":true,\"has_projects\":true,\"has_wiki\":true}" \
      | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('full_name','?'))" 2>/dev/null)"

    if [ "$full_name" = "?" ] || [ -z "$full_name" ]; then
      die "저장소 생성 실패 — GitHub API 응답을 확인할 수 없습니다."
    fi
    info "저장소 생성 완료: https://github.com/$full_name"
  else
    info "저장소 이미 존재: https://github.com/$GITHUB_USER/$repo_name"
  fi

  # git init
  if [ ! -d ".git" ]; then
    git init -q
    git branch -M main
  fi

  # remote 추가
  git remote add origin "https://github.com/$GITHUB_USER/$repo_name.git" 2>/dev/null \
    || git remote set-url origin "https://github.com/$GITHUB_USER/$repo_name.git"

  info "원격 저장소 연결 완료: origin → https://github.com/$GITHUB_USER/$repo_name.git"
}

# ── check ────────────────────────────────────────────────────────────────────
cmd_check() {
  local bad=""
  # .gitignore에 없는 민감 파일 확인
  if [ -f ".env" ]; then bad="$bad .env"; fi
  if [ -f "github-publish/.cred" ]; then bad="$bad github-publish/.cred"; fi
  if [ -f "*.log" ]; then bad="$bad *.log"; fi
  if [ -z "$bad" ]; then
    echo "걸림 없음"
  else
    echo "걸림:$bad"
  fi
}

# ── pages ────────────────────────────────────────────────────────────────────
cmd_pages() {
  require_token
  local tok="$(read_token)"
  local repo_name
  repo_name="$(basename "$(pwd)")"

  # Pages 활성화 (main 브랜치, 루트 폴더)
  curl -s -X PUT \
    -H "Authorization: token $tok" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "$GITHUB_API/repos/$GITHUB_USER/$repo_name/pages" \
    -d "{\"branch\":\"main\",\"path\":\"/\"}" \
    > /dev/null 2>&1 || true

  # Pages URL 조회
  local pages_url
  pages_url="$(curl -s -H "Authorization: token $tok" \
    "$GITHUB_API/repos/$GITHUB_USER/$repo_name/pages" \
    | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('html_url',''))" 2>/dev/null || echo "")"

  if [ -n "$pages_url" ]; then
    info "공개 주소: $pages_url"
    info " pushed 후 1~2분 안에 화면이 업데이트됩니다."
  else
    info "Pages 설정이 적용 중입니다. 1~2분 뒤 다시 확인하거나, 저장소 Settings → Pages에서 직접 Branch: main, Folder: / (root)로 설정해 주세요."
    info "예상 주소: https://$GITHUB_USER.github.io/$repo_name/"
  fi
}

# ── main ─────────────────────────────────────────────────────────────────────
GITHUB_USER="$(curl -s -H "Authorization: token $(read_token)" "$GITHUB_API/user" 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('login','?'))" 2>/dev/null || echo "?")"

case "${1:-}" in
  save-token)  shift; cmd_save_token "$1" ;;
  whoami)      cmd_whoami ;;
  start)       cmd_start ;;
  check)       cmd_check ;;
  pages)       cmd_pages ;;
  *)           echo "사용법: bash github-publish/gh.sh {save-token|whoami|start|check|pages}" ;;
esac
