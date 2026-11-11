# 2026-11-11 리뷰 및 배포

## 유지

- 회복: 신호봉 제외 **직전 24개 확정 일봉 전체**의 최저가. 최근 1~3일 포함.
- 아래꼬리 스윕 + SMA200 상승, 확정 시간봉 EMA9 확인 유지. 200반등/개장 묶음 알림 유지.
- 자동매매 없음. 종목군 CSV·운영 DB·.env 보존. 트봇과 공통 모듈을 강제 공유하지 않음.

## 수정

- 저장 보고서의 JSON 타입·빈 페이지 검사 공통화. 문자열을 페이지 목록처럼 한 글자씩 발송하는 오류와 손상된 저장 보고서 재발송 차단.
- 보고서 정책 버전 키 유지: 이전 기준 후보 재사용 안 함. 같은 정책의 일자별 중복 방지 유지.
- 회복 결과에 시가/고가/저가 및 기준선 탐색 시작일·끝일·24봉 수 저장. 실제 기준선 사후 확인 가능.
- 반복 루프 내부 import 정리. API 호출 추가 없음.
- 160개 오프라인 테스트 통과. `git diff --check` 통과.

## 남은 제한

- 공식 휴장/조기 폐장/특별 개장 캘린더 미구현. 평일 기준으로 데이터 누락을 거절하므로 휴장 뒤 정상 후보도 놓칠 수 있음.
- 일부 종목의 일봉/시간봉 부족 시 판정 보류. 장기 수익성 검증 아님.
- Telegram이 수신했지만 응답이 유실되면 재시도 중복 가능. 분할 보고서의 정상 응답 페이지는 재발송하지 않음.
- 손상된 보고서는 발송을 중단하고 오류를 보고하며 운영 DB를 자동 삭제/복구하지 않음.
- 배포한 날 정책 변경 보고서 1회 추가 가능. 실제 원격 배포·텔레그램 시험 발송·git push 하지 않음.

## PowerShell 배포

```powershell
cd "C:\Users\Administrator\Downloads\주식스캐너"
scp .\stock_scanner_review_20261111.tar.gz root@45.76.50.185:/root/
```

업로드 성공 후:

```powershell
ssh root@45.76.50.185 'set -e; umask 077; cd /root/stock_scanner; tar -czf /root/stock_scanner_before_review_$(date +%Y%m%d_%H%M%S).tar.gz src tests config scripts DEPLOY README.md pyproject.toml; systemctl stop stock-scanner; tar -xzf /root/stock_scanner_review_20261111.tar.gz; bash ./DEPLOY'
```

실패 시 서비스가 중지 상태일 수 있으므로 `DEPLOY_OK` 확인 후:

```powershell
ssh root@45.76.50.185 "systemctl is-active stock-scanner; journalctl -u stock-scanner --since=-10m --no-pager -o cat | tail -20"
```

패키지에는 .env, state, data/reference, .git, .venv가 포함되지 않음.
