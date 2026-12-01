# 웹 화면 비밀번호(STOCKAUTO_WEB_PASSWORD)를 .env에 저장합니다. 비밀번호는 화면에 표시되지 않습니다.
# 실행: powershell -ExecutionPolicy Bypass -File .\set_web_password.ps1
# Tailscale 없이 인터넷(Funnel 공개 주소)으로 접속할 때 이 비밀번호로 로그인합니다. 12자 이상, 다른 곳과 다른 값을 쓰세요.
$envFile = Join-Path $PSScriptRoot ".env"

function Read-Secret($prompt) {
    $secure = Read-Host $prompt -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

$first = Read-Secret "새 웹 비밀번호 (4자 이상, 4자리 숫자도 가능)"
if ($first.Length -lt 4) { Write-Host "4자 이상이어야 합니다. 변경하지 않았습니다."; exit 1 }
if ($first.Length -lt 12) { Write-Host "참고: 12자 미만은 추측당하기 쉬워, 로그인 5회 실패마다 1시간 이상 잠깁니다(본인도 잠길 수 있음)." }
if ($first -match '\s' -or $first.Contains('#')) { Write-Host "공백과 # 문자는 쓸 수 없습니다. 변경하지 않았습니다."; exit 1 }
$second = Read-Secret "한 번 더 입력"
if ($first -ne $second) { Write-Host "두 값이 다릅니다. 변경하지 않았습니다."; exit 1 }

$lines = @()
if (Test-Path $envFile) { $lines = @(Get-Content $envFile -Encoding UTF8 | Where-Object { $_ -notmatch '^\s*STOCKAUTO_WEB_PASSWORD\s*=' }) }
$lines += "STOCKAUTO_WEB_PASSWORD=$first"
[IO.File]::WriteAllLines($envFile, $lines, (New-Object Text.UTF8Encoding($false)))
Write-Host "저장했습니다. 웹 서버를 다시 시작해야 적용됩니다: Stop-ScheduledTask / Start-ScheduledTask -TaskName stockAuto-Web"
