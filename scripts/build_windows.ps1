<#
.SYNOPSIS
    Build WordCheck Windows x64 installers and portable zip packages (standard and/or full-csc).

.DESCRIPTION
    Packages WordCheck into a Windows tray desktop executable (PyInstaller onedir,
    no-console mode), runs end-to-end frozen smoke tests (both installed and portable modes),
    compiles Inno Setup 6 installers, and creates ready-to-run portable zip archives:
      - WordCheck-<version>-win64-standard-setup.exe
      - WordCheck-<version>-win64-standard-portable.zip
      - WordCheck-<version>-win64-full-csc-setup.exe
      - WordCheck-<version>-win64-full-csc-portable.zip

.EXAMPLE
    # Build standard edition (installer + portable zip) locally on Windows
    pwsh -File scripts/build_windows.ps1 -Edition standard

.EXAMPLE
    # Build full-csc edition using pre-exported ONNX weights
    pwsh -File scripts/build_windows.ps1 -Edition full-csc -CscModelDir .\data\models\macbert4csc

.EXAMPLE
    # Build portable zips only for both editions
    pwsh -File scripts/build_windows.ps1 -Edition both -SkipInstaller -ExportCscOnline
#>

[CmdletBinding()]
param(
    [ValidateSet("standard", "full-csc", "both")]
    [string]$Edition = "both",

    [string]$FrontendDist = "",

    [string]$CscModelDir = "",

    [switch]$ExportCscOnline,

    [ValidateSet("hf", "hf-mirror", "modelscope")]
    [string]$CscMirror = "hf-mirror",

    [string]$CscModelId = "shibing624/macbert4csc-base-chinese",

    [string]$PythonExe = "python",

    [string]$OutputDir = "",

    [switch]$SkipFrontendBuild,

    [switch]$SkipSmokeTest,

    [switch]$SkipInstaller,

    [switch]$SkipPortable
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PackagingDir = Join-Path $RepoRoot "packaging\windows"
$SpecFile = Join-Path $PackagingDir "wordcheck.spec"
$IssFile = Join-Path $PackagingDir "wordcheck.iss"
$BuildRoot = Join-Path $RepoRoot "build\windows"
$DistRoot = Join-Path $RepoRoot "dist"

if ([string]::IsNullOrWhiteSpace($FrontendDist)) {
    $FrontendDist = Join-Path $RepoRoot "frontend\dist"
}
if ([string]::IsNullOrWhiteSpace($OutputDir)) {
    $OutputDir = Join-Path $PackagingDir "out"
}

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [string]$WorkingDirectory = $RepoRoot
    )
    Write-Host ">>> $FilePath $($Arguments -join ' ')" -ForegroundColor Cyan
    Push-Location $WorkingDirectory
    try {
        & $FilePath @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw "Command failed with exit code ${LASTEXITCODE}: $FilePath $($Arguments -join ' ')"
        }
    }
    finally {
        Pop-Location
    }
}

function Get-AppVersion {
    $initPy = Join-Path $RepoRoot "backend\app\__init__.py"
    $content = Get-Content -Path $initPy -Raw -Encoding UTF8
    if ($content -match '__version__\s*=\s*"([^"]+)"') {
        return $Matches[1]
    }
    throw "Failed to parse __version__ from $initPy"
}

function Get-NumericVersion {
    param([string]$VersionStr)
    $nums = [regex]::Matches($VersionStr, '\d+') | ForEach-Object { $_.Value }
    $parts = @()
    foreach ($n in $nums) {
        if ($parts.Count -lt 4) { $parts += $n }
    }
    while ($parts.Count -lt 4) {
        $parts += "0"
    }
    return ($parts -join ".")
}

function Resolve-IsccPath {
    $cmd = Get-Command "iscc" -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    $candidates = @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    )
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    }
    foreach ($cand in $candidates) {
        if (Test-Path -Path $cand -PathType Leaf) {
            return $cand
        }
    }
    throw "Inno Setup 6 compiler (ISCC.exe) not found. Install Inno Setup 6 or add ISCC.exe to PATH."
}

function Ensure-FrontendBuilt {
    if (-not $SkipFrontendBuild) {
        $frontendDir = Join-Path $RepoRoot "frontend"
        Invoke-Checked -FilePath "npm" -Arguments @("ci") -WorkingDirectory $frontendDir
        Invoke-Checked -FilePath "npm" -Arguments @("run", "build") -WorkingDirectory $frontendDir
    }

    $indexFile = Join-Path $FrontendDist "index.html"
    if (-not (Test-Path -Path $indexFile -PathType Leaf)) {
        throw "Frontend build output missing index.html at $FrontendDist"
    }

    # Verify zero public CDN links in built frontend assets
    $cdnRegex = 'https?://(cdn\.|fonts\.googleapis\.com|unpkg\.com|cdn\.jsdelivr\.net)'
    $assetFiles = Get-ChildItem -Path $FrontendDist -Recurse -File -Include *.html, *.js, *.css, *.mjs
    foreach ($file in $assetFiles) {
        $hit = Select-String -Path $file.FullName -Pattern $cdnRegex -ErrorAction SilentlyContinue
        if ($hit) {
            throw "Public CDN reference detected in $($file.FullName): $($hit[0].Line)"
        }
    }
    Write-Host "[OK] Frontend dist verified (zero public CDN): $FrontendDist" -ForegroundColor Green
}

function Ensure-CscModelReady {
    param([string]$TargetModelDir)

    if (-not (Test-Path -Path (Join-Path $TargetModelDir "model.onnx") -PathType Leaf)) {
        if (-not $ExportCscOnline) {
            throw (
                "Full-CSC edition requires local ONNX model weights at '$TargetModelDir'. " +
                "Provide -CscModelDir <dir> or pass -ExportCscOnline."
            )
        }
        Write-Host "Exporting MacBERT4CSC ONNX model into $TargetModelDir via mirror=$CscMirror ..." -ForegroundColor Yellow
        $exportVenv = Join-Path $BuildRoot "venv-csc-export"
        if (-not (Test-Path $exportVenv)) {
            Invoke-Checked -FilePath $PythonExe -Arguments @("-m", "venv", $exportVenv)
        }
        $exportPy = Join-Path $exportVenv "Scripts\python.exe"
        Invoke-Checked -FilePath $exportPy -Arguments @("-m", "pip", "install", "--upgrade", "pip", "wheel")
        Invoke-Checked -FilePath $exportPy -Arguments @(
            "-m", "pip", "install",
            "--index-url", "https://download.pytorch.org/whl/cpu",
            "torch>=2.5,<2.9"
        )
        $exportDeps = @(
            "onnxruntime>=1.18,<2",
            "tokenizers>=0.19,<1.0",
            "numpy>=1.26,<3",
            "transformers>=4.48,<5",
            "optimum[onnxruntime]>=1.24,<2",
            "onnx"
        )
        if ($CscMirror -eq "modelscope") {
            $exportDeps += "modelscope"
        }
        Invoke-Checked -FilePath $exportPy -Arguments (@("-m", "pip", "install") + $exportDeps)
        Invoke-Checked -FilePath $exportPy -Arguments @(
            (Join-Path $RepoRoot "scripts\prepare_csc_model.py"),
            "--out-dir", $TargetModelDir,
            "--mirror", $CscMirror,
            "--model-id", $CscModelId
        )
    }

    Invoke-Checked -FilePath $PythonExe -Arguments @(
        (Join-Path $RepoRoot "scripts\prepare_csc_model.py"),
        "--verify-only",
        "--out-dir", $TargetModelDir
    )
    Write-Host "[OK] CSC ONNX model verified: $TargetModelDir" -ForegroundColor Green
}

function Invoke-SmokeTestExe {
    param(
        [Parameter(Mandatory = $true)][string]$ExePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [Parameter(Mandatory = $true)][string]$ExpectedDataDir,
        [Parameter(Mandatory = $true)][string]$Label,
        [int]$TimeoutSec = 90
    )

    $tempFatal = Join-Path ([System.IO.Path]::GetTempPath()) "wordcheck_fatal.log"
    if (Test-Path $tempFatal) {
        Remove-Item -Path $tempFatal -Force -ErrorAction SilentlyContinue
    }

    Write-Host ">>> Smoke testing ($Label): $ExePath $($Arguments -join ' ')" -ForegroundColor Cyan
    $proc = Start-Process -FilePath $ExePath -ArgumentList $Arguments -PassThru
    $exited = $proc.WaitForExit($TimeoutSec * 1000)

    $smokeLog = Join-Path $ExpectedDataDir "logs\wordcheck.log"
    $fatalLog = Join-Path $ExpectedDataDir "logs\fatal.log"
    foreach ($logFile in @($smokeLog, $fatalLog, $tempFatal)) {
        if (Test-Path $logFile) {
            Write-Host "--- Log ($Label): $logFile ---" -ForegroundColor DarkGray
            Get-Content -Path $logFile -Encoding UTF8 | ForEach-Object { Write-Host $_ }
            Write-Host "-------------------------------------" -ForegroundColor DarkGray
        }
    }

    if (-not $exited) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        throw "Smoke test ($Label) timed out after ${TimeoutSec}s!"
    }
    if ($proc.ExitCode -ne 0) {
        throw "Smoke test ($Label) failed with exit code $($proc.ExitCode)"
    }
}

function Build-Edition {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("standard", "full-csc")][string]$Ed,
        [Parameter(Mandatory = $true)][string]$AppVersion,
        [Parameter(Mandatory = $true)][string]$AppVersionNumeric,
        [string]$VerifiedCscDir = "",
        [string]$IsccPath = ""
    )

    Write-Host "`n============================================================" -ForegroundColor Magenta
    Write-Host " Building WordCheck v$AppVersion [$Ed]" -ForegroundColor Magenta
    Write-Host "============================================================" -ForegroundColor Magenta

    $venvDir = Join-Path $BuildRoot "venv-$Ed"
    $workDir = Join-Path $BuildRoot "pyinstaller-$Ed"
    $stageDir = Join-Path $PackagingDir "stage\$Ed"
    $bundleDir = Join-Path $DistRoot "WordCheck-$Ed"

    foreach ($cleanDir in @($workDir, $stageDir, $bundleDir)) {
        if (Test-Path $cleanDir) {
            Remove-Item -Path $cleanDir -Recurse -Force
        }
    }

    if (-not (Test-Path $venvDir)) {
        Invoke-Checked -FilePath $PythonExe -Arguments @("-m", "venv", $venvDir)
    }
    $venvPy = Join-Path $venvDir "Scripts\python.exe"
    Invoke-Checked -FilePath $venvPy -Arguments @("-m", "pip", "install", "--upgrade", "pip", "wheel")

    $extras = if ($Ed -eq "full-csc") { ".[desktop,csc]" } else { ".[desktop]" }
    Invoke-Checked -FilePath $venvPy -Arguments @("-m", "pip", "install", $extras, "pyinstaller>=6.10")

    $env:WORDCHECK_EDITION = $Ed
    $env:WORDCHECK_APP_VERSION = $AppVersion
    $env:WORDCHECK_FRONTEND_DIST = (Resolve-Path $FrontendDist).Path
    $env:WORDCHECK_STAGE_DIR = $stageDir

    Invoke-Checked -FilePath $venvPy -Arguments @(
        "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath", $DistRoot,
        "--workpath", $workDir,
        $SpecFile
    )

    $exePath = Join-Path $bundleDir "WordCheck.exe"
    if (-not (Test-Path -Path $exePath -PathType Leaf)) {
        throw "PyInstaller output missing $exePath"
    }

    # Bundle verified MacBERT4CSC ONNX weights next to WordCheck.exe for full-csc edition
    if ($Ed -eq "full-csc") {
        $destModelDir = Join-Path $bundleDir "models\macbert4csc"
        New-Item -ItemType Directory -Force -Path $destModelDir | Out-Null
        Copy-Item -Path (Join-Path $VerifiedCscDir "*") -Destination $destModelDir -Recurse -Force
        Invoke-Checked -FilePath $PythonExe -Arguments @(
            (Join-Path $RepoRoot "scripts\prepare_csc_model.py"),
            "--verify-only",
            "--out-dir", $destModelDir
        )
    }

    if (-not $SkipSmokeTest) {
        $smokeDataDir = Join-Path $BuildRoot "smoke-$Ed"
        if (Test-Path $smokeDataDir) {
            Remove-Item -Path $smokeDataDir -Recurse -Force
        }
        $cscExpectFlag = if ($Ed -eq "full-csc") { "--expect-csc-ready" } else { "--no-expect-csc-ready" }
        $smokeArgs = @(
            "--smoke-test",
            "--data-dir", $smokeDataDir,
            "--port", "18080",
            "--expect-frontend",
            "--no-expect-portable",
            $cscExpectFlag
        )
        Invoke-SmokeTestExe `
            -ExePath $exePath `
            -Arguments $smokeArgs `
            -ExpectedDataDir $smokeDataDir `
            -Label "$Ed-installed"
        Write-Host "[OK] Frozen executable smoke test passed for [$Ed]" -ForegroundColor Green
        Remove-Item -Path $smokeDataDir -Recurse -Force -ErrorAction SilentlyContinue
    }

    if (-not $SkipInstaller) {
        New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
        $resolvedOut = (Resolve-Path $OutputDir).Path
        $baseName = "WordCheck-$AppVersion-win64-$Ed-setup"
        Invoke-Checked -FilePath $IsccPath -Arguments @(
            "/Q",
            "/DAppVersion=$AppVersion",
            "/DAppVersionNumeric=$AppVersionNumeric",
            "/DEditionKey=$Ed",
            "/DSourceDir=$bundleDir",
            "/DOutputDir=$resolvedOut",
            "/DOutputBaseFilename=$baseName",
            $IssFile
        )

        $installerPath = Join-Path $resolvedOut "$baseName.exe"
        if (-not (Test-Path -Path $installerPath -PathType Leaf)) {
            throw "Expected Inno Setup installer not found: $installerPath"
        }
        $hash = (Get-FileHash -Path $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $shaFile = "$installerPath.sha256"
        Set-Content -Path $shaFile -Value "$hash  $baseName.exe" -Encoding ASCII
        $sizeMb = [math]::Round((Get-Item $installerPath).Length / 1MB, 2)
        Write-Host "[OK] Built installer: $installerPath ($sizeMb MB, sha256=$($hash.Substring(0, 16))...)" -ForegroundColor Green
    }

    if (-not $SkipPortable) {
        New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
        $resolvedOut = (Resolve-Path $OutputDir).Path
        $portableName = "WordCheck-$AppVersion-win64-$Ed-portable"
        $portableStageRoot = Join-Path $BuildRoot "portable-$Ed"
        $portableDir = Join-Path $portableStageRoot $portableName

        if (Test-Path $portableStageRoot) {
            Remove-Item -Path $portableStageRoot -Recurse -Force
        }
        New-Item -ItemType Directory -Force -Path $portableDir | Out-Null
        Copy-Item -Path (Join-Path $bundleDir "*") -Destination $portableDir -Recurse -Force

        # Marker file activating portable mode (saves all runtime files under <exe_dir>\data\)
        $flagText = @(
            "# WordCheck Portable Mode Marker"
            "# Keep this file next to WordCheck.exe to store all runtime data (DB, uploads, exports, logs, tmp)"
            "# inside .\data\ under the executable root directory instead of %LOCALAPPDATA%\WordCheck\data."
        ) -join "`r`n"
        [System.IO.File]::WriteAllText(
            (Join-Path $portableDir "portable.flag"),
            $flagText + "`r`n",
            [System.Text.UTF8Encoding]::new($false)
        )

        # Convenience batch launcher for offline-only mode (ASCII filename for max Windows compatibility)
        $offlineBat = @(
            "@echo off"
            'start "" "%~dp0WordCheck.exe" --offline-only'
        ) -join "`r`n"
        [System.IO.File]::WriteAllText(
            (Join-Path $portableDir "WordCheck-OfflineOnly.bat"),
            $offlineBat + "`r`n",
            [System.Text.Encoding]::ASCII
        )

        $editionCn = if ($Ed -eq "full-csc") { "完整离线版（内置 MacBERT4CSC 谐音模型）" } else { "标准离线版（轻量版）" }
        $readmeText = @(
            "WordCheck 技术报告检验工作台 v$AppVersion — 免安装便携版 [$editionCn]"
            "=========================================================================="
            ""
            "1. 直接运行："
            "   双击本目录下的 WordCheck.exe 即可启动（后台驻留系统托盘并自动打开浏览器）。"
            ""
            "2. 涉密纯离线模式："
            "   双击 WordCheck-OfflineOnly.bat（等效 --offline-only），代码层强制拦截一切大模型网络请求。"
            ""
            "3. 数据保存位置（纯便携隔离）："
            "   本目录包含 portable.flag 标记文件，所有运行产生的文件（workbench.db 数据库、"
            "   secret.key、上传文档 uploads、导出文件 exports、运行日志 logs 与临时缓存 tmp）"
            "   均保存在本根目录下的 data\ 文件夹中，不会写入系统 AppData；复制整个文件夹即可随身迁移。"
            "   注意：请将便携版解压到具有写入权限的目录（如桌面、D 盘等），勿放在 Program Files 只读目录。"
            ""
            "4. 退出方式："
            "   右键点击屏幕右下角系统托盘中的 WordCheck 图标 -> 选择「退出 WordCheck」。"
        ) -join "`r`n"
        [System.IO.File]::WriteAllText(
            (Join-Path $portableDir "README-Portable.txt"),
            $readmeText + "`r`n",
            [System.Text.UTF8Encoding]::new($true)
        )

        # Verify portable mode automatically writes data/workbench.db & data/logs into executable root
        if (-not $SkipSmokeTest) {
            $portableExe = Join-Path $portableDir "WordCheck.exe"
            $cscExpectFlag = if ($Ed -eq "full-csc") { "--expect-csc-ready" } else { "--no-expect-csc-ready" }
            $portableSmokeArgs = @(
                "--smoke-test",
                "--port", "18081",
                "--expect-frontend",
                "--expect-portable",
                $cscExpectFlag
            )
            $pDataDir = Join-Path $portableDir "data"
            Invoke-SmokeTestExe `
                -ExePath $portableExe `
                -Arguments $portableSmokeArgs `
                -ExpectedDataDir $pDataDir `
                -Label "$Ed-portable"
            if (-not (Test-Path -Path (Join-Path $pDataDir "workbench.db") -PathType Leaf)) {
                throw "Portable smoke test did not create expected database in executable root: $pDataDir\workbench.db"
            }
            Write-Host "[OK] Portable smoke test verified root data dir: $pDataDir" -ForegroundColor Green
            # Clean smoke-test runtime data before archiving so the shipped portable zip is pristine
            Remove-Item -Path $pDataDir -Recurse -Force
        }

        $zipPath = Join-Path $resolvedOut "$portableName.zip"
        if (Test-Path $zipPath) {
            Remove-Item -Path $zipPath -Force
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::CreateFromDirectory(
            $portableDir,
            $zipPath,
            [System.IO.Compression.CompressionLevel]::Optimal,
            $true,
            [System.Text.UTF8Encoding]::new($false)
        )
        if (-not (Test-Path -Path $zipPath -PathType Leaf)) {
            throw "Expected portable zip archive not found: $zipPath"
        }
        $zipHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
        $zipShaFile = "$zipPath.sha256"
        Set-Content -Path $zipShaFile -Value "$zipHash  $portableName.zip" -Encoding ASCII
        $zipSizeMb = [math]::Round((Get-Item $zipPath).Length / 1MB, 2)
        Write-Host "[OK] Built portable zip: $zipPath ($zipSizeMb MB, sha256=$($zipHash.Substring(0, 16))...)" -ForegroundColor Green
    }
}

$appVersion = Get-AppVersion
$appVersionNumeric = Get-NumericVersion -VersionStr $appVersion
Write-Host "WordCheck version: $appVersion (numeric: $appVersionNumeric), target edition(s): $Edition" -ForegroundColor Green

Ensure-FrontendBuilt

$isccPath = ""
if (-not $SkipInstaller) {
    $isccPath = Resolve-IsccPath
    Write-Host "[OK] Inno Setup compiler: $isccPath" -ForegroundColor Green
}

$editionsToBuild = if ($Edition -eq "both") { @("standard", "full-csc") } else { @($Edition) }

$resolvedCscDir = ""
if ($editionsToBuild -contains "full-csc") {
    $resolvedCscDir = if ([string]::IsNullOrWhiteSpace($CscModelDir)) {
        Join-Path $BuildRoot "csc-model"
    } else {
        $CscModelDir
    }
    Ensure-CscModelReady -TargetModelDir $resolvedCscDir
    $resolvedCscDir = (Resolve-Path $resolvedCscDir).Path
}

foreach ($ed in $editionsToBuild) {
    Build-Edition `
        -Ed $ed `
        -AppVersion $appVersion `
        -AppVersionNumeric $appVersionNumeric `
        -VerifiedCscDir $resolvedCscDir `
        -IsccPath $isccPath
}

Write-Host "`nAll requested Windows packaging tasks completed successfully." -ForegroundColor Green
