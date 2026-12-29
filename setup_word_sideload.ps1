# Word Editor Companion Add-in Paylaşılan Klasör ve TrustedCatalogs Kurulum Betiği
$ErrorActionPreference = "Stop"

$ShareName = "WordEditorCompanion"
$CatalogGuid = "{B21D2F4D-F3DD-4BD6-9985-29CA9FB766DB}"
$ManifestSrc = Join-Path $PSScriptRoot "manifest.xml"

if (-not (Test-Path $ManifestSrc)) {
    Write-Error "manifest.xml bulunamadı: $ManifestSrc"
    exit 1
}

# 1. Hedef klasör oluştur ve manifest.xml kopyala
$ShareDir = "C:\WordEditorCompanion"
try {
    if (-not (Test-Path $ShareDir)) {
        New-Item -ItemType Directory -Path $ShareDir -Force | Out-Null
    }
    Copy-Item -Path $ManifestSrc -Destination (Join-Path $ShareDir "manifest.xml") -Force
    Write-Host "[OK] manifest.xml kopyalandı -> $ShareDir\manifest.xml" -ForegroundColor Green
} catch {
    $ShareDir = Join-Path $PSScriptRoot "sideload"
    if (-not (Test-Path $ShareDir)) {
        New-Item -ItemType Directory -Path $ShareDir -Force | Out-Null
    }
    Copy-Item -Path $ManifestSrc -Destination (Join-Path $ShareDir "manifest.xml") -Force
    Write-Host "[UYARI] C:\WordEditorCompanion oluşturulamadı; yedek klasör kullanıldı -> $ShareDir\manifest.xml" -ForegroundColor Yellow
}

# 2. TrustedCatalogs Windows kayıt defteri kaydı (HKCU yönetici izni gerektirmez)
$RegPath = "HKCU:\Software\Microsoft\Office\16.0\WEF\TrustedCatalogs\$CatalogGuid"
$ShareUrl = "\\$env:COMPUTERNAME\$ShareName"

if (-not (Test-Path $RegPath)) {
    New-Item -Path $RegPath -Force | Out-Null
}
New-ItemProperty -Path $RegPath -Name "Id" -Value $CatalogGuid -PropertyType String -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "Url" -Value $ShareUrl -PropertyType String -Force | Out-Null
New-ItemProperty -Path $RegPath -Name "Flags" -Value 1 -PropertyType DWord -Force | Out-Null
Write-Host "[OK] TrustedCatalogs kaydı eklendi: $RegPath" -ForegroundColor Green
Write-Host "     Url=$ShareUrl | Flags=1 (Menüde göster)" -ForegroundColor Cyan

# 3. SMB Paylaşımı (New-SmbShare yönetici izni gerektirir)
$ExistingShare = Get-SmbShare -Name $ShareName -ErrorAction SilentlyContinue
if ($ExistingShare) {
    Write-Host "[OK] SMB paylaşımı zaten mevcut: $ShareUrl -> $($ExistingShare.Path)" -ForegroundColor Green
} else {
    $Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $Principal = New-Object Security.Principal.WindowsPrincipal($Identity)
    $IsAdmin = $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

    if ($IsAdmin) {
        New-SmbShare -Name $ShareName -Path $ShareDir -ReadAccess "Everyone" | Out-Null
        Write-Host "[OK] SMB paylaşımı oluşturuldu: $ShareUrl -> $ShareDir" -ForegroundColor Green
    } else {
        Write-Host "[BİLGİ] SMB paylaşımı oluşturmak için Yönetici yetkisi gerekiyor." -ForegroundColor Yellow
        Write-Host "        Lütfen PowerShell'i 'Yönetici olarak çalıştır' ile açıp şu komutu BİR KEZ çalıştırın:" -ForegroundColor Yellow
        Write-Host "        New-SmbShare -Name '$ShareName' -Path '$ShareDir' -ReadAccess 'Everyone'" -ForegroundColor White
    }
}
