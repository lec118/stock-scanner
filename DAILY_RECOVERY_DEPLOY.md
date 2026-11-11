# 일봉 회복 / 200반등 업데이트 — 2026-11-11

> 최신 개장 시각 알림 배포는 `OPENING_ALERTS_DEPLOY.md`를 따르세요. 아래 마감 후 배포 패키지/스케줄은 이전 버전 기록입니다.

## 변경 범위

- 새 판단: `src/stock_scanner/strategies/daily_recovery.py`
- 정규장 시간봉 수집·세션 처리: `src/stock_scanner/data/closed_hourly.py`, 기존 Naver/Yahoo/US provider 및 protocol
- 연결·로그·알림·중복 방지: `scanner.py`, `cli.py`, `signals.py`
- 기본 프로필: `config/settings.toml`
- 시간대 의존성: `pyproject.toml`, `DEPLOY`
- 회귀 테스트: `tests/test_daily_recovery.py`
- 기존 종목군 CSV 사용자 수정, 과거 성과 기록, 트봇은 수정하지 않음

회복은 4~24거래일 전 최저가를 당일 저가가 이탈하고 종가가 회복하며 SMA200이 상승해야 합니다. 정배열은 요구하지 않습니다. 200반등은 접촉봉 포함 3일 이내 양봉 인걸핑이며 SMA200 위 종가를 요구합니다. 두 유형 모두 신호일 마지막 온전한 정규장 1시간봉의 종가 > EMA9 확인이 필요합니다. 상세 기본값·데이터 한계는 README 참조.

## 검증 결과

- 오프라인 전체 138개 테스트 통과. 새 프로필 테스트 20개와 동시 발송·예약 만료·토큰 비노출 회귀 포함.
- 시세/알림 Mock으로 데이터 실패 재시도, 전송 실패 재시도, 동일 데이터 재사용, 재시작 후 영속 중복 방지 검증.
- 실제 공개 시세: 2026-11-10 삼성전자 230일봉/36시간봉, 애플 230일봉/156시간봉 수집 및 시간봉 필터 실행 확인. 두 종목의 회복 신호 발생을 의미하지 않음.
- 미국 DST, 미완성봉, 미래 봉 배제, 단축 마감봉 제외 및 누락 데이터 차단 검증.
- 실제 텔레그램 발송·VPS 배포·장기간 수익성 백테스트는 실행하지 않음.
- 공식 휴장/조기 폐장/특별 개장일 캘린더 미구현. 자료가 불충분하거나 세션이 맞지 않으면 알림 보류. 호가단위를 제공하지 않는 미국 종목은 시가 1틱 완화 없이 엄격하게 비교.

## VPS 배포 (로컬 PowerShell)

패키지는 코드·테스트·설정·문서만 포함합니다. `.env`, 종목군 CSV, 거래/알림 DB, 로컬 가상환경은 포함하지 않습니다. 기존 두 알림 이외의 추천은 새 설정에서 비활성화됩니다.

```powershell
cd "C:\Users\Administrator\Downloads\주식스캐너"
scp .\stock_scanner_reviewed_20261111.tar.gz root@45.76.50.185:/root/
```

업로드 성공 후 실행합니다. 백업 성공 전에는 서비스를 중단하지 않습니다. `DEPLOY`는 테스트 후 서비스를 재시작합니다. 실패하면 스캐너가 정지 상태로 남을 수 있으므로 `DEPLOY_OK`를 확인하세요.

```powershell
ssh root@45.76.50.185 'set -e; umask 077; cd /root/stock_scanner; tar -czf /root/stock_scanner_before_recovery_$(date +%Y%m%d_%H%M%S).tar.gz src tests config scripts DEPLOY README.md pyproject.toml; systemctl stop stock-scanner; tar -xzf /root/stock_scanner_reviewed_20261111.tar.gz; bash ./DEPLOY'
```

실패 시 로그를 보존하고 위 `stock_scanner_before_recovery_날짜_시간.tar.gz`에서 코드·설정을 복원한 뒤 `bash ./DEPLOY`로 재검증할 수 있습니다. DB와 `.env`를 삭제할 필요는 없습니다. `krx-stock-scanner`를 기존 서비스명으로 사용한다면 위 중지/확인 명령의 서비스명도 그 이름을 사용하세요.

## 배포 확인

```powershell
ssh root@45.76.50.185 'cd /root/stock_scanner && PYTHONPATH=src .venv/bin/python -m stock_scanner.cli status; systemctl is-active stock-scanner; journalctl -u stock-scanner --since=-10m --no-pager -o cat | tail -25'
```

`alert_profile`이 `DAILY_RECOVERY_V1`, 서비스가 `active`여야 합니다. 국내장은 15:45 KST, 미국장은 다음 날 06:30 KST에 확정 일봉을 평가합니다. 데이터 오류는 `reasons`/`errors`에서 확인합니다. 스케줄 전에는 후보가 없는 것이 아니라 아직 일봉이 확정되지 않은 상태일 수 있습니다.

## 오프라인 재검증

```powershell
$env:PYTHONPATH='src'
python -B -m unittest discover -s tests -v
python -B -m stock_scanner.cli --help
git diff --check
```

`run --once`는 텔레그램이 활성화되어 있으면 실제 알림을 전송하므로 오프라인 테스트 명령에 포함하지 않았습니다.
