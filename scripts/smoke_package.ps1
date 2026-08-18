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
$originalAgentStatePath = $env:VA_AGENT_STATE_PATH
$originalMimoApiKey = $env:MIMO_API_KEY

function Invoke-CheckedCommand {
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
    Invoke-CheckedCommand -Executable $PythonExecutable --version

    New-Item -ItemType Directory -Path $workDirectory -Force | Out-Null
    $buildEnvironment = Join-Path $workDirectory 'b'
    $distDirectory = Join-Path $workDirectory 'd'

    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    Invoke-CheckedCommand -Executable $PythonExecutable -m venv $buildEnvironment
    $buildPython = Join-Path $buildEnvironment 'Scripts\python.exe'
    Invoke-CheckedCommand -Executable $buildPython -m pip install --disable-pip-version-check 'build>=1.2.0'
    Invoke-CheckedCommand -Executable $buildPython -m build $projectRoot --outdir $distDirectory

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
    Invoke-CheckedCommand -Executable $buildPython -c $artifactCheck $wheel.FullName $sourceArchive.FullName

    foreach ($profile in $Profiles) {
        $profileDirectory = Join-Path $workDirectory $profile.Substring(0, 1)
        $environmentDirectory = Join-Path $profileDirectory 'v'
        New-Item -ItemType Directory -Path $profileDirectory -Force | Out-Null
        Invoke-CheckedCommand -Executable $PythonExecutable -m venv $environmentDirectory
        $profilePython = Join-Path $environmentDirectory 'Scripts\python.exe'
        $requirement = if ($profile -eq 'core') {
            $sourceArchive.FullName
        }
        else {
            "$($wheel.FullName)[$profile]"
        }

        $env:VA_DB_PATH = Join-Path $profileDirectory 'smoke.db'
        $env:VA_SECRET_KEY_FILE = Join-Path $profileDirectory '.secret_key'
        $env:VA_AGENT_STATE_PATH = Join-Path $profileDirectory 'agent_state.db'
        $env:MIMO_API_KEY = 'package-smoke-placeholder-key'

        Invoke-CheckedCommand -Executable $profilePython -m pip install --disable-pip-version-check $requirement
        Invoke-CheckedCommand -Executable $profilePython -c 'import src.video_agent.main; import web.backend.database'

        switch ($profile) {
            'knowledge' {
                $knowledgeStartupCode = @'
import os
from pathlib import Path
import sentence_transformers
import sqlite_vec
from web.backend.services.knowledge.fts_store import SqliteFTSStore
from web.backend.services.knowledge.vector_store import SqliteVecVectorStore

database_path = Path(os.environ["VA_DB_PATH"])
vector_store = SqliteVecVectorStore(database_path, dimension=3)
fts_store = SqliteFTSStore(database_path)
vector_store.clear()
fts_store.clear()
'@
                Invoke-CheckedCommand -Executable $profilePython -c $knowledgeStartupCode
            }
            'agent' {
                $agentStartupCode = @'
import os
from pathlib import Path
import langgraph
import langgraph.checkpoint.sqlite
from web.backend.services.agent import create_agent_checkpointer, create_long_term_memory_store

state_path = Path(os.environ["VA_AGENT_STATE_PATH"])
checkpointer = create_agent_checkpointer(state_path)
memory_store = create_long_term_memory_store(state_path)
try:
    checkpointer.saver.setup()
    memory_store.store.setup()
finally:
    checkpointer.close()
    memory_store.close()
'@
                Invoke-CheckedCommand -Executable $profilePython -c $agentStartupCode
            }
            'web' {
                $webStartupCode = @'
import asyncio
import aiofiles
import fastapi
import multipart
import uvicorn
import websockets
from web.backend.app import FRONTEND_DIST, app

async def verify_startup():
    assert (FRONTEND_DIST / "index.html").is_file()
    assert any(getattr(route, "name", None) == "static" for route in app.routes)
    async with app.router.lifespan_context(app):
        pass

asyncio.run(verify_startup())
'@
                Invoke-CheckedCommand -Executable $profilePython -c $webStartupCode
            }
        }

        if ($profile -eq 'core') {
            $consoleScript = Join-Path $environmentDirectory 'Scripts\video-annotate.exe'
            Invoke-CheckedCommand -Executable $consoleScript --help | Out-Null
            Invoke-CheckedCommand -Executable $consoleScript --version | Out-Null
            Invoke-CheckedCommand -Executable $consoleScript --validate-config | Out-Null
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
    if ($null -eq $originalAgentStatePath) {
        Remove-Item Env:VA_AGENT_STATE_PATH -ErrorAction SilentlyContinue
    }
    else {
        $env:VA_AGENT_STATE_PATH = $originalAgentStatePath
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
