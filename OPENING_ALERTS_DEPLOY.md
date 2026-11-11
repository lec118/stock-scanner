# 개장 시각 알림 — 2026-11-11

- 국내 평일 09:00 KST, 미국 현지 월~금 09:30 America/New_York 스캔 시작.
- 미국은 한국시간 22:30(서머타임) / 23:30(표준시). 전체 점검 후 시장별 후보를 한꺼번에 발송. 개별 종목 발송은 없음. 조회/재시도 시간만큼 수신이 늦어질 수 있음.
- 전 거래일 확정 일봉과 해당 신호일의 확정 1시간 EMA9 필터 사용. 당일 진행봉은 사용하지 않음.
- 후보 0건도 요약 발송. 데이터 실패와 후보 없음은 구분. 개장일별 중복 방지, 미국은 KST 자정 이후에도 같은 개장일로 처리.
- 데이터 실패 최대 3회/프로세스/시장 개장일 확인 후 보고서 한 번 생성. 완료 전 재시작 시 재시도 횟수 초기화. 생성된 보고서는 SQLite에 고정하고 재시작 시 미발송 페이지만 전송. 길이 제한을 넘는 경우에만 최소 분할. 이전 개별 발송에서 변경하는 날에는 묶음 보고서 1회 추가 가능.
- 휴장일/특별 개장일 공식 캘린더 미구현(주말만 제외). 휴장에는 데이터 미확인 안내 가능.
- 자동매매·청산·종목군 CSV·비밀 설정·DB·트봇 변경 없음.

검증: 오프라인 156개 테스트 통과. DST 여름/겨울, 개장 전 차단, 장 종료 후 지연 실행 차단, KST 자정 중복, 0건·전송 실패·데이터 실패 재시도, 9종목 단일 알림·120종목 누락 없는 길이 분할·부분 발송 실패 후 재시작 포함. 실제 Telegram 전송/VPS 배포는 하지 않음.

## PowerShell 배포

```powershell
cd "C:\Users\Administrator\Downloads\주식스캐너"
scp .\stock_scanner_batch_20261111.tar.gz root@45.76.50.185:/root/
```

업로드 성공 후:

```powershell
ssh root@45.76.50.185 'set -e; umask 077; cd /root/stock_scanner; tar -czf /root/stock_scanner_before_batch_$(date +%Y%m%d_%H%M%S).tar.gz src tests config scripts DEPLOY README.md pyproject.toml; systemctl stop stock-scanner; tar -xzf /root/stock_scanner_batch_20261111.tar.gz; bash ./DEPLOY'
```

기존 `.env`, `state`, `data/reference`는 패키지에 없으며 덮어쓰지 않음. 백업 실패 시 서비스 중지 전 종료. 설치/테스트 실패 시 서비스가 멈춰 있을 수 있으므로 `DEPLOY_OK`와 아래 상태 확인 필수. 기존 서비스가 `krx-stock-scanner`이면 해당 이름으로 중지/확인.

```powershell
ssh root@45.76.50.185 "systemctl is-active stock-scanner; journalctl -u stock-scanner --since=-10m --no-pager -o cat | tail -25"
```

예상 스케줄 로그: `KRX_DAILY@09:00 Asia/Seoul, US_DAILY@09:30 America/New_York`.
