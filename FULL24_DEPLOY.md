# 직전 24개 일봉 전체 최저가 수정

현재 기준: `DAILY_RECOVERY_V3_FULL_24_LOWER_WICK`.
최근 1~3일 제외를 제거. 신호봉 제외 직전 24거래일 최저가를 아래꼬리로 이탈/회복해야 함.
미코 형태(최근 더 낮은 저점 존재)는 거절. SMA200 상승, 신호일 시간봉 EMA9, 200반등 유지.
트봇 변경 없음. 수익률 최적화나 30일 대비 우수성 검증은 아님.
보고서 정책 키 갱신으로 이전 후보 재사용 방지. 배포 당일 새 기준 묶음 1회 추가 가능.

PowerShell 업로드:

```powershell
cd "C:\Users\Administrator\Downloads\주식스캐너"
scp .\stock_scanner_full24_20261111.tar.gz root@45.76.50.185:/root/
```

업로드 성공 후:

```powershell
ssh root@45.76.50.185 'set -e; umask 077; cd /root/stock_scanner; tar -czf /root/stock_scanner_before_full24_$(date +%Y%m%d_%H%M%S).tar.gz src tests config scripts DEPLOY README.md pyproject.toml; systemctl stop stock-scanner; tar -xzf /root/stock_scanner_full24_20261111.tar.gz; bash ./DEPLOY'
```

설치/검사 실패 시 서비스가 중지되어 있을 수 있음. `DEPLOY_OK` 확인 후:

```powershell
ssh root@45.76.50.185 "systemctl is-active stock-scanner; journalctl -u stock-scanner --since=-10m --no-pager -o cat | tail -20"
```

패키지는 .env/운영 DB/종목군 CSV/.git/.venv를 포함하지 않음.
