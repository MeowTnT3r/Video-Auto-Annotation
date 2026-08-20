param(
    [string]$PythonExecutable = "python"
)

$ErrorActionPreference = "Stop"

$pythonCommand = Get-Command $PythonExecutable -ErrorAction Stop
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$previousPythonPath = $env:PYTHONPATH
$previousPipNoCache = $env:PIP_NO_CACHE_DIR

$versionOutput = & $pythonCommand.Source --version 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Unable to read the Python version from $($pythonCommand.Source)."
}

$versionText = $versionOutput -join ""
if ($versionText -notmatch '^Python (?<major>\d+)\.(?<minor>\d+)') {
    throw "Unexpected Python version output: $versionText"
}

$pythonVersion = [Version]::new(
    [int]$Matches.major,
    [int]$Matches.minor
)
if ($pythonVersion -lt [Version]::new(3, 10) -or $pythonVersion -ge [Version]::new(3, 14)) {
    throw "Python $pythonVersion is unsupported; expected >=3.10,<3.14."
}
Write-Output $versionText

function Invoke-PythonCheck {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    & $pythonCommand.Source @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Python check failed with exit code ${LASTEXITCODE}: $($Arguments -join ' ')"
    }
}

try {
    $env:PYTHONPATH = if ($previousPythonPath) {
        "$projectRoot$([IO.Path]::PathSeparator)$previousPythonPath"
    } else {
        $projectRoot
    }
    $env:PIP_NO_CACHE_DIR = "1"

    Push-Location $projectRoot
    try {
        Invoke-PythonCheck -Arguments @("-m", "mypy")
        Invoke-PythonCheck -Arguments @(
            "-m",
            "compileall",
            "-q",
            "src",
            "web/backend",
            "scripts"
        )
        Invoke-PythonCheck -Arguments @(
            "-m",
            "pytest",
            "-q",
            "--basetemp",
            ".scratch/pytest-backend-basetemp"
        )
    } finally {
        Pop-Location
    }
} finally {
    [Environment]::SetEnvironmentVariable("PYTHONPATH", $previousPythonPath, "Process")
    [Environment]::SetEnvironmentVariable("PIP_NO_CACHE_DIR", $previousPipNoCache, "Process")
}
