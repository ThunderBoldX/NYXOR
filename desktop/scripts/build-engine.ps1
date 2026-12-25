param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$desktopRoot = Split-Path $PSScriptRoot -Parent
$coreRoot = Join-Path (Split-Path $desktopRoot -Parent) 'core'
# Some bundled Python distributions supply an adjacent SSL distrust list.
$sslDenylist = & $Python -c "import pathlib, ssl; print(pathlib.Path(ssl.__file__).with_name('codex-rejected-cas.pem'))"
$extraData = @()
if (Test-Path -LiteralPath $sslDenylist -PathType Leaf) { $extraData = @('--add-data', "$sslDenylist;.") }
$version = (Get-Content -LiteralPath "$desktopRoot/package.json" -Raw | ConvertFrom-Json).version
$versionTuple = ($version.Split('.') + '0') -join ', '
$versionFile = "$desktopRoot/build/nyxor-version.txt"
New-Item -ItemType Directory -Path "$desktopRoot/build" -Force | Out-Null
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($versionTuple), prodvers=($versionTuple)),
  kids=[
    StringFileInfo([StringTable('040904b0', [
      StringStruct('CompanyName', 'ThunderBoldX'),
      StringStruct('FileDescription', 'NYXOR'),
      StringStruct('FileVersion', '$version'),
      StringStruct('OriginalFilename', 'NYXOR.exe'),
      StringStruct('ProductName', 'NYXOR'),
      StringStruct('ProductVersion', '$version'),
    ])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])]),
  ],
)
"@ | Set-Content -LiteralPath $versionFile -Encoding ascii
& $Python -m PyInstaller @extraData --noconfirm --clean --onedir --console --name NYXOR --icon "$desktopRoot/assets/nyxor.ico" --version-file $versionFile --paths $coreRoot --collect-submodules nyxor --collect-submodules aiohttp --collect-all rich --collect-submodules yarl --hidden-import nyxor_core --hidden-import nyxor_miner --hidden-import nyxor_channels --hidden-import nyxor_campaigns --hidden-import nyxor_points --hidden-import nyxor_rewards --hidden-import nyxor_player --hidden-import constants --hidden-import version --add-data "$coreRoot/nyxor/locales;locales" --distpath "$desktopRoot/engine" --workpath "$desktopRoot/build" --specpath "$desktopRoot/build" "$desktopRoot/backend.py"
if ($LASTEXITCODE -ne 0) { throw 'Engine build failed' }
