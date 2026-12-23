<#
.SYNOPSIS
  One-time, interactive setup of the DISPOSABLE local PostgreSQL test database for Twiggy Genie.

.DESCRIPTION
  Run this yourself in a normal PowerShell window (it asks for the PostgreSQL administrator password):

      powershell -ExecutionPolicy Bypass -File scripts\setup_pg_test_db.ps1

  It creates, and only creates:
    * role      twiggy_test        LOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOREPLICATION, random 256-bit password
    * database  twiggy_genie_test  owned by twiggy_test, PUBLIC access revoked
    * the comment marker the test safety guard requires on that database
  and appends TEST_DATABASE_URL to the git-ignored .env (existing values are never touched).

  Secrets: the administrator password is read as a SecureString and lives only in this process's environment
  variable PGPASSWORD while psql runs. The new role's password is generated here, written to .env and never
  printed. SQL is sent to psql through stdin, not the command line. Error text is scrubbed of both passwords.
  It does not change pg_hba.conf or any server setting, and it never touches any other role or database.
  If the role or database already exists it stops without changing anything.
#>
[CmdletBinding()]
param(
    [string]$PgHost = "127.0.0.1",
    [int]$Port = 5432,
    [string]$AdminUser = "postgres",
    [string]$PsqlPath = "C:\Program Files\PostgreSQL\18\bin\psql.exe"
)

$ErrorActionPreference = "Stop"
$RoleName = "twiggy_test"
$DbName = "twiggy_genie_test"
$Marker = "twiggy-genie disposable test database"   # must match tests/pg_support.py DISPOSABLE_MARKER
$RepoRoot = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $RepoRoot ".env"
$script:Secrets = @()

function Redact([string]$Text) {
    foreach ($secret in $script:Secrets) { if ($secret) { $Text = $Text.Replace($secret, "***") } }
    return $Text
}

function ConvertFrom-PgBool([string]$Value) {
    # psql prints a bare boolean as t/f, but a boolean concatenated into text with || becomes true/false.
    # Accept both spellings, case-insensitively; anything else (empty, NULL, 1, yes, ...) is an error, never a guess.
    switch ($Value.Trim().ToLowerInvariant()) {
        { $_ -in @("t", "true") } { return $true }
        { $_ -in @("f", "false") } { return $false }
        default { throw "Unexpected boolean value from PostgreSQL: '$Value'." }
    }
}

function Invoke-Psql {
    param([string]$Sql, [string]$Database = "postgres", [string]$User = $AdminUser, [switch]$Scalar)
    $psqlArgs = @("-h", $PgHost, "-p", $Port, "-U", $User, "-d", $Database, "-w", "-X", "-q", "-v", "ON_ERROR_STOP=1")
    if ($Scalar) { $psqlArgs += "-tA" }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"      # native stderr must not abort the script by itself
    try { $output = $Sql | & $PsqlPath @psqlArgs 2>&1; $code = $LASTEXITCODE } finally { $ErrorActionPreference = $previous }
    $text = Redact (($output | ForEach-Object { "$_" }) -join "`n").Trim()
    if ($code -ne 0) { throw "psql failed: $text" }
    return $text
}

try {
    if (-not (Test-Path $PsqlPath)) { throw "psql not found at $PsqlPath (use -PsqlPath)." }
    if (-not (Test-Path $EnvFile)) { throw ".env not found at the repository root; create it first (it already holds your DATABASE_URL)." }
    $envText = [IO.File]::ReadAllText($EnvFile)
    if ($envText -match '(?m)^\s*TEST_DATABASE_URL\s*=\s*\S') { throw "TEST_DATABASE_URL is already set in .env; nothing to do." }

    $secure = Read-Host "PostgreSQL administrator ('$AdminUser') password (typing is hidden)" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $adminPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    if (-not $adminPassword) { throw "No password entered." }
    $script:Secrets += $adminPassword
    $env:PGPASSWORD = $adminPassword

    $info = Invoke-Psql -Scalar "select current_user || '|' || (select rolsuper from pg_roles where rolname = current_user)::text || '|' || split_part(version(), ',', 1);"
    $parts = $info.Split("|")
    if ($parts.Count -ne 3) { throw "Unexpected reply while checking the administrator account." }
    $isSuperuser = ConvertFrom-PgBool $parts[1]     # throws on anything that is not clearly true or false
    Write-Host "Connected as $($parts[0]) (superuser: $isSuperuser) to $($parts[2])"
    if (-not $isSuperuser) { throw "The administrator account must be a superuser for this one-time setup." }

    $roleCount = [int](Invoke-Psql -Scalar "select count(*) from pg_roles where rolname = '$RoleName';")
    $dbCount = [int](Invoke-Psql -Scalar "select count(*) from pg_database where datname = '$DbName';")
    if ($roleCount -ne 0 -or $dbCount -ne 0) {
        throw "Role '$RoleName' or database '$DbName' already exists. Nothing was changed. Remove them yourself in pgAdmin if you want to start over."
    }

    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $newPassword = [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")   # 43 URL-safe characters
    $script:Secrets += $newPassword

    # Keep the password out of the server log (a superuser may change these for its own session).
    Invoke-Psql "SET log_statement = 'none'; SET log_min_error_statement = 'panic'; CREATE ROLE $RoleName LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '$newPassword';" | Out-Null
    Write-Host "Created role $RoleName (non-superuser)"
    Invoke-Psql "CREATE DATABASE $DbName OWNER $RoleName;" | Out-Null
    Invoke-Psql "COMMENT ON DATABASE $DbName IS '$Marker';" | Out-Null
    Invoke-Psql "REVOKE ALL ON DATABASE $DbName FROM PUBLIC;" | Out-Null
    Write-Host "Created database $DbName owned by $RoleName, with the disposable-database marker"

    $url = "postgresql://" + "${RoleName}:${newPassword}@${PgHost}:${Port}/${DbName}"   # assembled from parts: no credential-shaped literal in the source
    $prefix = if ($envText.Length -gt 0 -and -not $envText.EndsWith("`n")) { "`n" } else { "" }
    [IO.File]::AppendAllText($EnvFile, "$prefix`n# Local disposable PostgreSQL database for integration tests only (never Neon).`nTEST_DATABASE_URL=$url`n", (New-Object Text.UTF8Encoding($false)))
    Write-Host "Appended TEST_DATABASE_URL to .env (value not shown; all other .env values untouched)"

    $env:PGPASSWORD = $newPassword
    $check = Invoke-Psql -User $RoleName -Database $DbName -Scalar "select current_user || '|' || current_database() || '|' || (select rolsuper from pg_roles where rolname = current_user)::text || '|' || coalesce(shobj_description((select oid from pg_database where datname = current_database()), 'pg_database') = '$Marker', false)::text || '|' || coalesce(inet_server_addr()::text, 'socket');"
    $fields = $check.Split("|")
    if ($fields.Count -ne 5) { throw "Unexpected reply while verifying the new role. The role, database and .env entry were already created; check them in pgAdmin." }
    $newIsSuperuser = ConvertFrom-PgBool $fields[2]
    $markerOk = ConvertFrom-PgBool $fields[3]
    if ($fields[0] -ne $RoleName -or $fields[1] -ne $DbName -or $newIsSuperuser -or -not $markerOk) {
        throw "Verification FAILED (user=$($fields[0]), database=$($fields[1]), superuser=$newIsSuperuser, marker_ok=$markerOk). The role, database and .env entry were already created; review them in pgAdmin before running any tests."
    }
    Write-Host "Verified login as the new role: user=$($fields[0]) database=$($fields[1]) superuser=$newIsSuperuser marker_ok=$markerOk server=$($fields[4])"
    Write-Host "`nDone. No password was printed. Tell Claude: 'PostgreSQL test setup complete'."
}
finally {
    Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    $adminPassword = $null; $newPassword = $null; $url = $null; $script:Secrets = @()
}
