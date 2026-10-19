# 국내·미국 주식 일봉 추천 스캐너

트레이딩 봇과 분리된 KOSPI·KOSDAQ 및 NASDAQ·NYSE 보통주 추천 전용 프로젝트입니다. 계좌 조회·주문·포지션 변경 기능은 구현하지 않았으며 텔레그램 `sendMessage`만 사용합니다.

## 시장별 실행 정책

- 국내장: 평일 15:40 KST (정규장 마감 10분 후)에 당일 확정 일봉을 즉시 평가합니다.
- 미국장: 화요일~토요일 06:30 KST에 직전 미국 정규장 완성 일봉을 평가합니다.
- 미국장 현재 거래일은 16:15 ET 이후에만 완성봉으로 인정합니다.
- 미국 일봉은 네이버 해외증권 데이터를 우선 사용하고, 일시적 장애 시 Yahoo 데이터를 대체 경로로 사용합니다.
- `run --market all`은 두 시장을 독립적으로 스케줄링하므로 한 시장의 실패가 다른 시장 실행을 막지 않습니다.
- 미국 공휴일은 현재 공식 거래소 캘린더가 아닌 평일 기준 fallback을 사용합니다.

```powershell
python -m stock_scanner.cli run --market all
python -m stock_scanner.cli run --market us --once
python -m stock_scanner.cli refresh-universe --market all
```

## 현재 라이브 전략

`#5 일봉 중기 수급건조·쌍바닥 턴업`(`daily_medium_swing`), `#2 일봉 주도봉 눌림`, `#3 와이코프 스프링`, `#4 일봉 EMA50/SMA20 재점화`가 활성화되어 있으며, 2단계 본절(BEP) 래칫(`+2.0%` 1차 50% 반익절 → `+0.3%` 본절 스탑 → `SMA20` 추세 러너) 가이드가 함께 제공됩니다. #4 상세 기준과 한계는 `DAILY_COMPRESSION_POLICY.md`를 참고하세요.

미국장 #2에서 주도봉 고점을 돌파했지만 과거에 확인된 더 높은 저항이 없으면 저항·예상 손익비는 미산정(`-`)으로 표시합니다. 임의의 2R 목표를 만들지 않으며, 해당 후보는 S등급으로 승격하지 않습니다. 이 표시는 수익 가능성의 보증이 아닙니다.

1. 확정 일봉 `종가 > EMA9 > SMA20 > EMA50`, 세 이평선 상승
2. 최근 전고를 넘는 양봉 주도봉과 평소 대비 1.5배 이상의 거래대금
3. 주도봉 이후 2~6거래일 동안 거래대금·변동폭 수축
4. 눌림 저점이 상승 SMA20 지지 구역과 이전 상승 저점을 보존
5. 완성된 양봉이 EMA9와 직전 일봉 고가를 회복
6. 구조 손절까지 최대 8%, 주도봉 고점까지 최소 1.5R

저스템 2026-09 구조를 동작 검증용 레퍼런스로 사용했지만 종목 코드·날짜·가격 특례는 없습니다. 기존 60분 #2와 #3 W는 코드 보존 상태로 비활성화되어 추천에 섞이지 않습니다.

추천은 매일 09:05 KST 이후 한 번 수행하며 당일 미완성 일봉은 사용하지 않습니다. 같은 확정 일봉 신호는 SQLite identity로 중복 발송하지 않고, 텔레그램 전송 실패 건만 다음 폴링에서 재시도합니다.

## 데이터와 한계

- 일봉 OHLCV: 네이버 금융 fchart
- 종목군: 유동성·시가총액·재무 기본 필터를 통과한 KOSPI/KOSDAQ 보통주
- 일봉 거래대금: 정확 거래대금이 없으면 `종가 × 거래량` 추정치로 명시
- 네이버 엔드포인트는 공식·버전 보장 API가 아니므로 응답 검증 실패 시 신호를 만들지 않음
- 휴장일 판단은 현재 평일 fallback이며 공식 거래소 캘린더 어댑터는 미구현
- 자동매매와 수익 보장은 없음

## 시장 국면 판단

평일 08:50 KST에 KOSPI·KOSDAQ의 완성된 지수 일봉을 확인하고 규칙 기반으로 BULL/CHOP/BEAR를 기록합니다. 지수 60봉이 부족하거나 최근 데이터가 7일 이상 오래되면 `UNKNOWN`으로 기록하며 이 상태는 추천 조건을 변경하지 않습니다. 유효한 판단은 24시간 유지되어 다음 미국장 종료 후 스캔에도 적용됩니다. 미국장에는 직전 한국장 기준의 국면이 적용되므로 미국 시장 자체의 별도 국면 판정은 아닙니다. 한국장 BEAR가 미국장 후보까지 차단할 수 있으며, 시장별 국면 분리는 별도 정책 변경과 검증이 필요합니다.

유효한 국면이 BEAR이고 신규 추천이 차단되면 #2·#4를 평가하지 않습니다. CHOP에서는 S등급만 남기고, 국면별 #2 최소 손익비와 #4 거래대금·압축폭 기준을 전략 평가에 전달합니다. 기존 보유 종목을 변경하는 기능은 없습니다.

유료 OpenAI API는 기본 비활성화입니다. `OPENAI_API_KEY`만 설정해도 호출하지 않으며, 운영자가 `.env`에 `STOCK_SCANNER_PAID_API=1`까지 명시한 경우에만 사용합니다. API 응답이 유효하지 않으면 규칙 기반 판정으로 돌아갑니다.

## 로컬 실행

```powershell
Set-Location -LiteralPath "C:\Users\Administrator\Downloads\주식스캐너"
$env:PYTHONPATH='src'
python -m unittest discover -s tests -v
python -m stock_scanner.cli run --once
python -m stock_scanner.cli status
```

`.env`에는 아래 값을 저장합니다.

```dotenv
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

## 종목군 갱신

```powershell
stock-scanner.cmd refresh-universe
stock-scanner.cmd status
```

기본값은 시가총액 300억원 이상, 일 거래대금 50억원 이상이며 시장별 거래대금 상위 종목을 사용합니다. ETF·ETN·스팩·우선주·관리/거래정지·재무 위험 종목은 제외합니다.

## Linux VPS 배포

```bash
cd /root/stock_scanner
chmod +x DEPLOY scripts/install_systemd.sh
./DEPLOY
```

## 주봉 추천 (중기 추세)
 
- 국내주식(KRX) 주봉: 토요일 09:00 KST에 직전 주 완성봉 스캔
- 미국주식(US) 주봉: 토요일 06:35 KST에 금요일 정규장 마감 확정 주봉 스캔
- 국장·미장 모두 동일한 주봉 전략(#1 첫 눌림목 및 #4 베이스 수축 돌파)으로 통일 적용됩니다.
- 월봉 추천은 장대양봉 후 음봉 눌림폭(-20~-30%) 과다 및 실전 매매 호흡 괴리로 기본 비활성화(`enabled = false`)되었습니다.
- 주봉의 저항가와 예상 손익비는 확인 가능한 구조가 없으면 `-`로 표시합니다. 추천 알림은 자동 주문이나 수익 보장이 아닙니다.

기존 `stock-scanner.service`가 있으면 재사용하여 중복 실행을 방지합니다. 종목군은 평일 16:40 KST에 갱신됩니다.

```bash
systemctl status stock-scanner
journalctl -u stock-scanner -f
systemctl list-timers krx-stock-universe.timer
```

## 테스트

```powershell
$env:PYTHONPATH='src'
python -m unittest discover -s tests -v
python -m compileall -q src tests
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deploy.ps1 -CheckOnly
```

테스트는 저스템형 일봉 패턴, 당일 미완성 일봉 배제, 거래량 동반 지지 붕괴 거절, 일봉 전용 모드의 분봉 API 미호출, 데이터 검증, 중복 알림 및 텔레그램 토큰 비노출을 확인합니다.
