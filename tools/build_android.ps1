# Build the Kuttichathan phone app and put it where the laptop serves it.
#
#   powershell -ExecutionPolicy Bypass -File tools\build_android.ps1
#
# Output: dist\kuttichathan.apk  (git-ignored — never committed or pushed).
# The laptop hands it to your phone through a one-time QR link in the
# Remote Control window ("Get the phone app").
#
# Needs: JDK 17 and the Android SDK. ANDROID_HOME defaults to
# %LOCALAPPDATA%\Android\Sdk. The release signing key is created on the first
# run in android\kuttichathan-release.jks with android\keystore.properties —
# both git-ignored. Keep a backup of them: updates to the installed app must
# be signed with the same key.

$ErrorActionPreference = "Stop"
$repo    = Split-Path -Parent $PSScriptRoot
$android = Join-Path $repo "android"
$dist    = Join-Path $repo "dist"

if (-not $env:ANDROID_HOME) { $env:ANDROID_HOME = Join-Path $env:LOCALAPPDATA "Android\Sdk" }
if (-not $env:JAVA_HOME) {
    $jdk = Get-ChildItem "C:\Program Files\Microsoft" -Directory -Filter "jdk-17*" -ErrorAction SilentlyContinue |
           Select-Object -First 1
    if ($jdk) { $env:JAVA_HOME = $jdk.FullName }
}
if (-not $env:JAVA_HOME) { throw "JDK 17 not found. Install: winget install Microsoft.OpenJDK.17" }
$env:Path = "$env:JAVA_HOME\bin;$env:Path"

Set-Content -Path (Join-Path $android "local.properties") `
    -Value ("sdk.dir=" + ($env:ANDROID_HOME -replace '\\', '\\')) -Encoding ascii

# One-time release key (random passwords, stored only in keystore.properties).
$props = Join-Path $android "keystore.properties"
$jks   = Join-Path $android "kuttichathan-release.jks"
if (-not (Test-Path $props)) {
    $pw = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 24 | ForEach-Object { [char]$_ })
    & "$env:JAVA_HOME\bin\keytool.exe" -genkeypair -v -keystore $jks -alias chathan `
        -keyalg RSA -keysize 2048 -validity 10000 -storepass $pw -keypass $pw `
        -dname "CN=Kuttichathan, O=AFLAHAFI" | Out-Null
    Set-Content -Path $props -Encoding ascii -Value @(
        "storeFile=kuttichathan-release.jks",
        "storePassword=$pw",
        "keyAlias=chathan",
        "keyPassword=$pw"
    )
    Write-Host "Created release key: $jks (back it up; it is git-ignored)"
}

Push-Location $android
try {
    & .\gradlew.bat --no-daemon assembleRelease
    if ($LASTEXITCODE -ne 0) { throw "Gradle build failed" }
} finally { Pop-Location }

New-Item -ItemType Directory -Force $dist | Out-Null
$apk = Join-Path $android "app\build\outputs\apk\release\app-release.apk"
Copy-Item $apk (Join-Path $dist "kuttichathan.apk") -Force
$hash = (Get-FileHash (Join-Path $dist "kuttichathan.apk") -Algorithm SHA256).Hash
Write-Host "Built dist\kuttichathan.apk  SHA-256 $hash"
