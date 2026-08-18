[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$PythonExecutable,

    [ValidateSet('core', 'knowledge', 'agent', 'web')]
    [string[]]$Profiles = @('core', 'knowledge', 'agent', 'web'),

    [switch]$KeepWorkDirectory
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$smokeRoot = Join-Path ([System.IO.Path]::GetTempPath()) 'vaa'
$workDirectory = Join-Path $smokeRoot ([guid]::NewGuid().ToString('N').Substring(0, 8))
$originalPythonPath = $env:PYTHONPATH
$originalDatabasePath = $env:VA_DB_PATH
$originalSecretKeyPath = $env:VA_SECRET_KEY_FILE
$originalMimoApiKey = $env:MIMO_API_KEY

function Invoke-CheckedPython {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Executable,

        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$Arguments
    )

    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Python command failed with exit code ${LASTEXITCODE}: $Executable $Arguments"
    }
}

try {
    if (-not (Test-Path -LiteralPath $PythonExecutable -PathType Leaf)) {
        throw "Python executable not found: $PythonExecutable"
    }
    Invoke-CheckedPython -Executable $PythonExecutable --version

    New-Item -ItemType Directory -Path $workDirectory -Force | Out-Null
    $buildEnvironment = Join-Path $workDirectory 'b'
    $distDirectory = Join-Path $workDirectory 'd'

    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    Invoke-CheckedPython -Executable $PythonExecutable -m venv $buildEnvironment
    $buildPython = Join-Path $buildEnvironment 'Scripts\python.exe'
    Invoke-CheckedPython -Executable $buildPython -m pip install --disable-pip-version-check 'build>=1.2.0'
    Invoke-CheckedPython -Executable $buildPython -m build $projectRoot --outdir $distDirectory

    $wheel = Get-ChildItem -LiteralPath $distDirectory -Filter 'video_auto_annotation-*.whl' -File
    $sourceArchive = Get-ChildItem -LiteralPath $distDirectory -Filter 'video_auto_annotation-*.tar.gz' -File
    if ($wheel.Count -ne 1 -or $sourceArchive.Count -ne 1) {
        throw 'Expected exactly one wheel and one source archive.'
    }
    $artifactCheck = @'
import sys
import tarfile
import zipfile

wheel_path, source_path = sys.argv[1:]
with zipfile.ZipFile(wheel_path) as archive:
    members = archive.namelist()
with tarfile.open(source_path, "r:gz") as archive:
    members.extend(member.name for member in archive.getmembers())

forbidden = (
    "/.env",
    "/.pytest_cache/",
    "/.scratch/",
    "/__pycache__/",
    ".db",
    ".sqlite",
    ".pyc",
)
violations = [
    member for member in members
    if any(marker in f"/{member.lower()}" for marker in forbidden)
]
if violations:
    raise SystemExit("Forbidden release members: " + ", ".join(violations))
'@
    Invoke-CheckedPython -Executable $buildPython -c $artifactCheck $wheel.FullName $sourceArchive.FullName

    foreach ($profile in $Profiles) {
        $profileDirectory = Join-Path $workDirectory $profile.Substring(0, 1)
        $environmentDirectory = Join-Path $profileDirectory 'v'
        New-Item -ItemType Directory -Path $profileDirectory -Force | Out-Null
        Invoke-CheckedPython -Executable $PythonExecutable -m venv $environmentDirectory
        $profilePython = Join-Path $environmentDirectory 'Scripts\python.exe'
        $requirement = if ($profile -eq 'core') {
            $wheel.FullName
        }
        else {
            "$($wheel.FullName)[$profile]"
        }

        Invoke-CheckedPython -Executable $profilePython -m pip install --disable-pip-version-check $requirement
        Invoke-CheckedPython -Executable $profilePython -c 'import src.video_agent.main; import web.backend.database'

        switch ($profile) {
            'knowledge' {
                Invoke-CheckedPython -Executable $profilePython -c 'import sentence_transformers; import sqlite_vec; import web.backend.services.knowledge'
            }
            'agent' {
                Invoke-CheckedPython -Executable $profilePython -c 'import langgraph; import langgraph.checkpoint.sqlite; import web.backend.services.agent'
            }
            'web' {
                Invoke-CheckedPython -Executable $profilePython -c 'import aiofiles; import fastapi; import multipart; import uvicorn; import websockets; import web.backend.app'
            }
        }

        if ($profile -eq 'core') {
            $consoleScript = Join-Path $environmentDirectory 'Scripts\video-annotate.exe'
            $env:VA_DB_PATH = Join-Path $profileDirectory 'smoke.db'
            $env:VA_SECRET_KEY_FILE = Join-Path $profileDirectory '.secret_key'
            $env:MIMO_API_KEY = 'package-smoke-placeholder-key'
            & $consoleScript --help | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw 'video-annotate --help failed.'
            }
            & $consoleScript --version | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw 'video-annotate --version failed.'
            }
            & $consoleScript --validate-config | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw 'video-annotate --validate-config failed.'
            }
        }

        Write-Host "[PASS] $profile package profile"
    }

    Write-Host "[PASS] Built and smoke-tested package artifacts in $distDirectory"
}
finally {
    if ($null -eq $originalPythonPath) {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    }
    else {
        $env:PYTHONPATH = $originalPythonPath
    }
    if ($null -eq $originalDatabasePath) {
        Remove-Item Env:VA_DB_PATH -ErrorAction SilentlyContinue
    }
    else {
        $env:VA_DB_PATH = $originalDatabasePath
    }
    if ($null -eq $originalSecretKeyPath) {
        Remove-Item Env:VA_SECRET_KEY_FILE -ErrorAction SilentlyContinue
    }
    else {
        $env:VA_SECRET_KEY_FILE = $originalSecretKeyPath
    }
    if ($null -eq $originalMimoApiKey) {
        Remove-Item Env:MIMO_API_KEY -ErrorAction SilentlyContinue
    }
    else {
        $env:MIMO_API_KEY = $originalMimoApiKey
    }

    if (-not $KeepWorkDirectory -and (Test-Path -LiteralPath $workDirectory)) {
        $resolvedRoot = [System.IO.Path]::GetFullPath($smokeRoot)
        $resolvedWorkDirectory = [System.IO.Path]::GetFullPath($workDirectory)
        if (-not $resolvedWorkDirectory.StartsWith($resolvedRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to remove unexpected smoke directory: $resolvedWorkDirectory"
        }
        Remove-Item -LiteralPath $resolvedWorkDirectory -Recurse -Force
    }
}
