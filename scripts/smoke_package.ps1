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
$managedEnvironmentVariables = @(
    'PYTHONPATH',
    'VA_DB_PATH',
    'VA_SECRET_KEY_FILE',
    'VA_AGENT_STATE_PATH',
    'MIMO_API_KEY'
)
$environmentSnapshot = @{}
foreach ($variableName in $managedEnvironmentVariables) {
    $environmentSnapshot[$variableName] = [System.Environment]::GetEnvironmentVariable($variableName, 'Process')
}

function Invoke-CheckedCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Executable,

        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$Arguments
    )

    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Executable $Arguments"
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
        $installedModuleCheck = @'
import site
from pathlib import Path
import src.video_agent.main
import web.backend.database

site_roots = [Path(root).resolve() for root in site.getsitepackages()]
for module in (src.video_agent.main, web.backend.database):
    module_path = Path(module.__file__).resolve()
    if not any(module_path.is_relative_to(root) for root in site_roots):
        raise SystemExit(f"Module was not imported from the isolated environment: {module_path}")
'@

        Push-Location -LiteralPath $profileDirectory
        try {
            Invoke-CheckedCommand -Executable $profilePython -c $installedModuleCheck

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
        }
        finally {
            Pop-Location
        }

        Write-Host "[PASS] $profile package profile"
    }

    Write-Host "[PASS] Built and smoke-tested package artifacts in $distDirectory"
}
finally {
    foreach ($variableName in $managedEnvironmentVariables) {
        [System.Environment]::SetEnvironmentVariable(
            $variableName,
            $environmentSnapshot[$variableName],
            'Process'
        )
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
