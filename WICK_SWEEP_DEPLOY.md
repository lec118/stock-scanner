# 2026-11-11 아래꼬리 스윕

이 문서는 이전 버전 기록입니다. 최근 1~3일을 포함하는 전체 24봉 수정 배포는 `FULL24_DEPLOY.md`를 사용하세요.

- 회복에 `low < 기준선 < min(open, close)` 추가. 4~24거래일 기준선, SMA200 상승, 신호일 확정 시간봉 EMA9 필터 유지.
- 양봉/음봉/도지 허용. 꼬리 비율·종목 특례 없음. 200반등 변경 없음. 주식 숏 전략 신설 없음.
- 전 거래일 신호를 다음 거래일 개장에 시장별 묶음 발송. 기존 당일 보고서는 다시 보내지 않음.
- 오프라인 전체 157개 테스트 통과. 수익성 백테스트·원격 배포·실제 Telegram 발송은 수행하지 않음.

PowerShell:

```powershell
cd "C:\Users\Administrator\Downloads\주식스캐너"
scp .\stock_scanner_wick_20261111.tar.gz root@45.76.50.185:/root/
```

업로드 성공 후:

```powershell
ssh root@45.76.50.185 'set -e; umask 077; cd /root/stock_scanner; tar -czf /root/stock_scanner_before_wick_$(date +%Y%m%d_%H%M%S).tar.gz src tests config scripts DEPLOY README.md pyproject.toml; systemctl stop stock-scanner; tar -xzf /root/stock_scanner_wick_20261111.tar.gz; bash ./DEPLOY'
```

패키지에서 .env, state, data, .git, .venv 제외. 설치/테스트 실패 시 서비스가 중지된 상태일 수 있으므로 DEPLOY_OK와 상태 확인 필요.

```powershell
ssh root@45.76.50.185 "systemctl is-active stock-scanner; journalctl -u stock-scanner --since=-10m --no-pager -o cat | tail -20"
```
