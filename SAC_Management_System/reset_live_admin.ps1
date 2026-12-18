# Reset the live site's admin password without showing the database link anywhere.
# Run from PowerShell:  .\reset_live_admin.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host ""
Write-Host "Live site cha DATABASE_URL paste kara (Ctrl+V kiwa right-click), mag Enter daba." -ForegroundColor Green
Write-Host "Paste kelele screen var disnar nahi, te normal aahe." -ForegroundColor Green
$secure = Read-Host "DATABASE_URL" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

# Accept the value as copied from Vercel or Neon: drop "DATABASE_URL=", "psql", quotes and spaces.
$value = $value.Trim()
$value = $value -replace '^\s*(DATABASE_URL|POSTGRES_URL)\s*=\s*', ''
$value = $value -replace "^\s*psql\s+", ''
$value = $value.Trim().Trim('"').Trim("'").Trim()

if ($value -notmatch '^postgres(ql)?(\+psycopg)?://[^/\s]+@[^/\s]+/\S*$') {
    Write-Host ""
    Write-Host "Hi value barobar nahi. Ti 'postgresql://' kiwa 'postgres://' ne suru vhayla havi aani tyat '@' asava." -ForegroundColor Red
    Write-Host "Vercel -> sac-card-management-system -> Settings -> Environment Variables -> DATABASE_URL chi puri value copy kara." -ForegroundColor Red
    exit 1
}

$env:DATABASE_URL = $value
try {
    Write-Host ""
    Write-Host "Database shi joDtoy... navin admin password don vela vicharla jaail (kamit kami 12 akshare)." -ForegroundColor Green
    & "$PSScriptRoot\.venv\Scripts\flask.exe" --app app reset-admin-password
    if ($LASTEXITCODE -eq 0) {
        Write-Host ""
        Write-Host "Zale! Aata https://sac-card-management-system.vercel.app/admin/login var 'admin' aani navin password ne login kara." -ForegroundColor Green
    }
} finally {
    Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
    $value = $null
}
