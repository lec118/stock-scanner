# scripts/clean_local_scheduler.ps1
# Run in Administrator PowerShell on this Windows machine to clean up duplicate local scheduled tasks

$ErrorActionPreference = 'SilentlyContinue'

Write-Host "=== 주식 스캐너 로컬 중복 데몬 정리 스크립트 ==="

$tasks = @('KRX-Stock-Scanner', 'KRX-Stock-Universe')
foreach ($task in $tasks) {
    $existing = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Host "-> 윈도우 작업 스케줄러 삭제: $task"
        Unregister-ScheduledTask -TaskName $task -Confirm:$false
    } else {
        Write-Host "-> 등록된 작업 없음: $task"
    }
}

Write-Host "-> 백그라운드 프로세스(PID 9716, 9736 등) 종료 시도..."
Stop-Process -Id 9716, 9736, 2992 -Force -ErrorAction SilentlyContinue

Write-Host "=== 정리 완료: 이제 리눅스 VPS 서버에서만 단독 실행됩니다 ==="
