# Copy the live SAC data from the old database (Neon) into the new one (Supabase),
# then set a new admin password on the new database.
# The links are typed with hidden input and are never shown or saved.
# Run:  powershell -ExecutionPolicy Bypass -File .\move_to_supabase.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Read-DatabaseLink([string]$label) {
    $secure = Read-Host $label -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $value = $value.Trim()
    $value = $value -replace '^\s*(SAC_DATABASE_URL|DATABASE_URL|POSTGRES_URL)\s*=\s*', ''
    $value = $value -replace "^\s*psql\s+", ''
    $value = $value.Trim().Trim('"').Trim("'").Trim()
    if ($value -match '\[YOUR-[A-Z-]*PASSWORD\]') {
        Write-Host "Link madhe [YOUR-...PASSWORD] ajun aahe. Tithe Supabase project cha database password taka." -ForegroundColor Red
        exit 1
    }
    if ($value -notmatch '^postgres(ql)?(\+psycopg)?://[^/\s]+@[^/\s]+/\S*$') {
        Write-Host "Hi link barobar nahi. Ti 'postgresql://' kiwa 'postgres://' ne suru vhayla havi aani tyat '@' asava." -ForegroundColor Red
        if ($value.Length -eq 0) {
            Write-Host "Kahich paste zale nahi (0 akshare): link copy zalich nahi. Parat copy kara." -ForegroundColor Red
        } else {
            $startsRight = $value.StartsWith("postgres")
            Write-Host ("Paste zalele: {0} akshare; 'postgres' ne suru hote: {1}" -f $value.Length, $startsRight) -ForegroundColor Red
        }
        exit 1
    }
    return $value
}

Write-Host ""
Write-Host "Step 1: JUNA database (Neon) - Shrutika chya Vercel madhil DATABASE_URL paste kara, Enter daba." -ForegroundColor Green
Write-Host "Paste kelele screen var disnar nahi, te normal aahe." -ForegroundColor Green
$old = Read-DatabaseLink "Juna DATABASE_URL"
Write-Host ""
Write-Host "Step 2: NAVIN database (Supabase) - Connect -> Direct -> Transaction pooler chi URI paste kara, Enter daba." -ForegroundColor Green
$new = Read-DatabaseLink "Navin Supabase URL"
if ($new -notmatch 'supabase') {
    Write-Host "Dusri link Supabase chi distat nahi. Kahi copy kele nahi." -ForegroundColor Red
    exit 1
}

try {
    Write-Host ""
    Write-Host "Data copy hot aahe... juna database fakt vachla jato, tyat kahi badalat nahi." -ForegroundColor Green
    $env:SAC_COPY_FROM = $old
    $env:SAC_COPY_TO = $new
    & "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\copy_database.py"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Copy purna zale nahi. Juna database aani site jashi hoti tashich aahet." -ForegroundColor Red
        exit 1
    }

    Write-Host ""
    Write-Host "Step 3: navin admin password don vela type kara (kamit kami 12 akshare)." -ForegroundColor Green
    Remove-Item Env:SAC_COPY_FROM, Env:SAC_COPY_TO -ErrorAction SilentlyContinue
    $env:DATABASE_URL = $new
    & "$PSScriptRoot\.venv\Scripts\flask.exe" --app app reset-admin-password
    if ($LASTEXITCODE -eq 0) {
        Write-Host ""
        Write-Host "Zale! Data Supabase madhe copy zala aani admin password set zala." -ForegroundColor Green
        Write-Host "Aata Vercel madhe SAC_DATABASE_URL naavane hich Supabase link taka aani Redeploy kara." -ForegroundColor Green
    }
} finally {
    Remove-Item Env:SAC_COPY_FROM, Env:SAC_COPY_TO, Env:DATABASE_URL -ErrorAction SilentlyContinue
    $old = $null; $new = $null
}
