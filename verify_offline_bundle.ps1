$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$manifestPath = Join-Path $root "offline_bundle_sha256.txt"

if (-not (Test-Path -LiteralPath $manifestPath)) {
    Write-Host "[ERROR] offline_bundle_sha256.txt is missing." -ForegroundColor Red
    exit 1
}

try {
    $checked = 0
    foreach ($line in Get-Content -LiteralPath $manifestPath) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) {
            continue
        }
        $parts = $trimmed -split "\s+", 2
        if ($parts.Count -ne 2) {
            throw "Invalid manifest line: $line"
        }
        $expected = $parts[0].ToLowerInvariant()
        $relative = $parts[1].Replace("/", [IO.Path]::DirectorySeparatorChar)
        $filePath = Join-Path $root $relative
        if (-not (Test-Path -LiteralPath $filePath)) {
            throw "Missing file: $relative"
        }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $filePath).Hash.ToLowerInvariant()
        if ($actual -ne $expected) {
            throw "Checksum mismatch: $relative"
        }
        $checked++
    }
    Write-Host "[OK] Verified $checked offline package files." -ForegroundColor Green
    exit 0
}
catch {
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
