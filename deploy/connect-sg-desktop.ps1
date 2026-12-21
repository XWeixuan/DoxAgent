# Keep this window open while using the Singapore desktop.
$ErrorActionPreference = 'Stop'
$rdpPort = 14389
if (Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $rdpPort -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Port $rdpPort is already listening. Use mstsc /v:127.0.0.1:$rdpPort if it is the existing SG tunnel."
    exit 1
}
Write-Host "Connecting via authenticated Singapore HTTPS, with SSH as fallback. Open mstsc /v:127.0.0.1:$rdpPort after the transport connects. Ctrl+C stops the tunnel."
$bridgeScript = Join-Path $PSScriptRoot 'desktop-websocket-bridge.py'
$bridgeConfig = Join-Path $env:USERPROFILE '.doxagent-desktop/bridge.json'
if ((Test-Path -LiteralPath $bridgeConfig) -and
    (Test-Path -LiteralPath $bridgeScript) -and
    (Get-Command python.exe -ErrorAction SilentlyContinue)) {
    & python.exe $bridgeScript --port $rdpPort
    Write-Warning 'HTTPS desktop transport exited. Retrying native Singapore SSH.'
}
$sshAlias = 'doxagent-sg'
while ($true) {
    $routeArguments = @()
    if ($sshAlias -eq 'doxagent-sg') {
        $routeArguments = @('-o', 'ProxyCommand=none')
    }
    & ssh @routeArguments -N -o BatchMode=yes -o ConnectTimeout=15 -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -L "127.0.0.1:${rdpPort}:127.0.0.1:3389" $sshAlias
    # Keep a working direct tunnel until it exits, then retry the proxy first.
    $sshAlias = if ($sshAlias -eq 'doxagent-sg-rdp') { 'doxagent-sg' } else { 'doxagent-sg-rdp' }
    Write-Host "SSH tunnel exited ($LASTEXITCODE); retrying in 5 seconds. Check Clash if this repeats."
    Start-Sleep -Seconds 5
}
