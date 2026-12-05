# Встановлення LaserPrep (запускається з «Встановити (один раз).bat»)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$py   = Join-Path $root 'python'
$ld   = Join-Path $root 'libredwg'
$tmp  = Join-Path $env:TEMP 'laserprep_setup'
New-Item -ItemType Directory -Force $tmp | Out-Null

function Step($t) { Write-Host ''; Write-Host "==> $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "    $t" -ForegroundColor Green }

try {
    Get-ChildItem $root -Recurse -File | Unblock-File -ErrorAction SilentlyContinue

    # 1. Python (вбудована версія, нічого не встановлює в систему)
    Step 'Крок 1 з 3. Python'
    if (-not (Test-Path (Join-Path $py 'python.exe'))) {
        Write-Host '    Завантажую Python (близько 11 МБ)...'
        $zip = Join-Path $tmp 'python.zip'
        Invoke-WebRequest 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip' -OutFile $zip -UseBasicParsing
        Expand-Archive $zip -DestinationPath $py -Force
    }
    $pth = Get-ChildItem $py -Filter 'python3*._pth' | Select-Object -First 1
    $zipname = (Get-ChildItem $py -Filter 'python3*.zip' | Select-Object -First 1).Name
    Set-Content $pth.FullName "$zipname`r`n.`r`nLib\site-packages`r`nimport site" -Encoding Ascii
    Ok 'Python готовий.'

    # 2. Бібліотеки: беруться з program\wheels, якщо там є; інакше завантажуються з PyPI (з перевіркою SHA256)
    Step 'Крок 2 з 3. Бібліотеки для креслень'
    $sp = Join-Path $py 'Lib\site-packages'
    New-Item -ItemType Directory -Force $sp | Out-Null
    $wd = Join-Path $root 'program\wheels'
    $wheels = @(
        @('contourpy-1.4.0-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/50/a9/dab08786bb4d77ef9a046b3c1be923be4e73c5d07d91f5a54e8ea9b09e41/contourpy-1.4.0-cp312-cp312-win_amd64.whl', '6e697d94e69f499ff6bebb899cae97a58d5d14f0e1fe9568b43a0248d2f9af8c'),
        @('cycler-0.12.1-py3-none-any.whl', 'https://files.pythonhosted.org/packages/e7/05/c19819d5e3d95294a6f5947fb9b9629efb316b96de511b418c53d245aae6/cycler-0.12.1-py3-none-any.whl', '85cef7cff222d8644161529808465972e51340599459b8ac3ccbac5a854e0d30'),
        @('ezdxf-1.4.5-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/15/70/20c5e40264bf395a0f605dc97c4971339d711867aee383f49f9d9da10e27/ezdxf-1.4.5-cp312-cp312-win_amd64.whl', 'ff7e9fe0e7367e6f07c99b894d03e362c5e3b94dea0760f1f1ecb5bfd8cccb5d'),
        @('fonttools-4.68.0-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/1c/3e/ef786310a3774ae7aacaa288ca6d1e1dfd03c24214137478e4b630b76af0/fonttools-4.68.0-cp312-cp312-win_amd64.whl', 'fedc183bdbc3fdbfbdca26e0e04566d089cbb404712509a4e824608e9304cc77'),
        @('kiwisolver-1.5.1-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/6e/7c/7b210498f9f92e1cd7855f260fa69ef056881087b199ee20c208f0e4189a/kiwisolver-1.5.1-cp312-cp312-win_amd64.whl', '06a6917674de9e0fe3f66f5430787f59a9f2ddb64af9b714eaec547e29ef5c19'),
        @('matplotlib-3.11.2-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/04/93/0d239bde12b308262265c2d98909b2f0ecad2b5deeae96241642e822e9c7/matplotlib-3.11.2-cp312-cp312-win_amd64.whl', 'c5c1c68ee401fc98271263410f0e5ce88285abacf7627132914e8adf3d70ff43'),
        @('numpy-2.5.5-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/d1/71/b1ce51834c21020d189332979d38ba7350eb6cd7ca8c8ec424a663b0ca6f/numpy-2.5.5-cp312-cp312-win_amd64.whl', '919eb420662b0b4ba34889df503f3d5329775b0c1d5f7e5f5af4fba8315b1e30'),
        @('packaging-26.3-py3-none-any.whl', 'https://files.pythonhosted.org/packages/63/34/ba1c580383c9eada3711951fef0795c80b829a078d72188184bcab9dd527/packaging-26.3-py3-none-any.whl', 'd7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c'),
        @('pillow-13.0.0-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/ff/cd/73a79ecdc822076002eb24b5e1e4a530b0bb5310fcb6d239abbec877110b/pillow-13.0.0-cp312-cp312-win_amd64.whl', 'ff3fe9eb621fbb9db4c4be33ab946f6bac5f98ab50ca8d3260503653656c961b'),
        @('pyparsing-3.3.3-py3-none-any.whl', 'https://files.pythonhosted.org/packages/38/bb/d215ee7c73b61497b28a5503f9f53523f294fcc936762b7caf90e0c1c2b5/pyparsing-3.3.3-py3-none-any.whl', 'ece8c00a69cf01b45d0b1dedabb469c90d8caf996d4fda40f147627a122849a4'),
        @('python_dateutil-4.0.0-py3-none-any.whl', 'https://files.pythonhosted.org/packages/2f/a9/52b89563d154433d79b51ed1eb4842bf7334cb2696891a7fe135618853d7/python_dateutil-4.0.0-py3-none-any.whl', 'a5e246f79eb80475e691bf93862cead98decd8a498cf53ba0516fcdc0f50dc1c'),
        @('shapely-2.2.0-cp312-cp312-win_amd64.whl', 'https://files.pythonhosted.org/packages/f6/26/ba9192f0a72c830aa8cc1c61e207ada57cc54b7de81668b1836f575ee717/shapely-2.2.0-cp312-cp312-win_amd64.whl', '90895df6542ae039fc6557dec6194e3509e883fbd6f5788e3c3e7a38fe46b257'),
        @('typing_extensions-4.16.0-py3-none-any.whl', 'https://files.pythonhosted.org/packages/49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl', '481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8'),
        @('tzdata-2026.6-py2.py3-none-any.whl', 'https://files.pythonhosted.org/packages/0a/66/9a06c2227fedfd4919f0eaaa8b94377d9730882a7e4f95823c9a331ab5e1/tzdata-2026.6-py2.py3-none-any.whl', '0a10eec6e13ef16b627fabed9a5f2ba61a62b1c67f327305f4e7e412a70b4aec')
    )
    $need = @($wheels | Where-Object { -not (Test-Path (Join-Path $sp ('.ok_' + $_[0]))) })
    if ($need.Count -gt 0) { Write-Host '    Завантажую бібліотеки (близько 36 МБ, кілька хвилин)...' }
    foreach ($w in $need) {
        $local = Join-Path $wd $w[0]
        $z = Join-Path $tmp ($w[0] + '.zip')
        if (Test-Path $local) { Copy-Item $local $z -Force }
        else {
            $tries = 0
            while ($true) {
                try { Invoke-WebRequest $w[1] -OutFile $z -UseBasicParsing; break }
                catch { $tries++; if ($tries -ge 3) { throw "Не вдалося завантажити $($w[0])" }; Start-Sleep 3 }
            }
        }
        $h = (Get-FileHash $z -Algorithm SHA256).Hash.ToLower()
        if ($h -ne $w[2]) { throw "Файл $($w[0]) пошкоджений (контрольна сума не збігається). Запустіть ще раз." }
        Expand-Archive $z -DestinationPath $sp -Force
        Set-Content (Join-Path $sp ('.ok_' + $w[0])) 'ok' -Encoding Ascii
        Write-Host "    $($w[0].Split('-')[0])"
    }
    Ok 'Бібліотеки встановлені.'

    # 3. LibreDWG — читання DWG
    Step 'Крок 3 з 3. Програма для читання DWG (LibreDWG)'
    $exe = Get-ChildItem $ld -Recurse -Filter 'dwg2dxf.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $exe) {
        Write-Host '    Шукаю останню версію на GitHub...'
        $hdr = @{ 'User-Agent' = 'LaserPrep' }
        $asset = $null
        $rels = Invoke-RestMethod 'https://api.github.com/repos/LibreDWG/libredwg/releases?per_page=30' -Headers $hdr
        foreach ($r in $rels) {
            $asset = $r.assets | Where-Object { $_.name -match 'win64.*\.zip$' } | Select-Object -First 1
            if ($asset) { break }
        }
        if (-not $asset) { throw 'Не знайшов LibreDWG для Windows на GitHub.' }
        Write-Host "    Завантажую $($asset.name)..."
        $zip = Join-Path $tmp 'libredwg.zip'
        Invoke-WebRequest $asset.browser_download_url -OutFile $zip -UseBasicParsing -Headers $hdr
        Expand-Archive $zip -DestinationPath $ld -Force
        $exe = Get-ChildItem $ld -Recurse -Filter 'dwg2dxf.exe' | Select-Object -First 1
        if (-not $exe) { throw 'У завантаженому архіві немає dwg2dxf.exe' }
    }
    Ok "Знайдено: $($exe.FullName)"

    # Перевірка
    Step 'Перевірка'
    $env:PYTHONUTF8 = '1'
    & (Join-Path $py 'python.exe') -c "import ezdxf, shapely, matplotlib; print('    OK: всі частини на місці')"
    if ($LASTEXITCODE -ne 0) { throw 'Python не зміг завантажити бібліотеки.' }

    Write-Host ''
    Write-Host '==================================================' -ForegroundColor Green
    Write-Host '  ГОТОВО. Програму встановлено.' -ForegroundColor Green
    Write-Host '  Тепер перетягуйте креслення на' -ForegroundColor Green
    Write-Host '  «Зробити DXF для лазера».' -ForegroundColor Green
    Write-Host '==================================================' -ForegroundColor Green
}
catch {
    Write-Host ''
    Write-Host 'ПОМИЛКА ВСТАНОВЛЕННЯ:' -ForegroundColor Red
    Write-Host $_.Exception.Message -ForegroundColor Red
    Write-Host ''
    Write-Host 'Перевірте інтернет і запустіть ще раз. Якщо не допомогло —'
    Write-Host 'сфотографуйте це вікно і надішліть Тарасу.'
}
