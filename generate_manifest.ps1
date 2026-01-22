param(
    [string]$Version = "",
    [string]$Url = "",
    [string]$Notes = "",
    [string]$ExeName = "SearchPhoto.exe",
    [string]$Output = "manifest.json"
)

function Get-ExeHashInfo {
    <#
    函数名：Get-ExeHashInfo
    功能作用：读取 EXE 并计算 sha256 与 size。
    参数意义：
      - ExePath: 可执行文件路径。
    返回值：哈希表（包含 sha256/size）。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$ExePath
    )
    # 计算 SHA256 哈希
    $hash = (Get-FileHash -Algorithm SHA256 -Path $ExePath).Hash.ToLower()
    # 读取文件大小并格式化为带千分位的字符串
    $sizeBytes = (Get-Item -Path $ExePath).Length
    $sizeText = $sizeBytes.ToString("N0", [System.Globalization.CultureInfo]::InvariantCulture)
    return @{
        sha256 = $hash
        size   = $sizeText
    }
}

function Read-ManifestFile {
    <#
    函数名：Read-ManifestFile
    功能作用：读取 manifest.json 并保留用户填写字段。
    参数意义：
      - ManifestPath: manifest.json 路径。
      - DefaultVersion: 缺失 version 时的默认值。
      - DefaultUrl: 缺失 url 时的默认值。
      - DefaultNotes: 缺失 notes 时的默认值。
    返回值：有序哈希表（包含 version/url/sha256/size/notes 及其他字段）。
    #>
    param(
        [Parameter(Mandatory = $true)][string]$ManifestPath,
        [string]$DefaultVersion,
        [string]$DefaultUrl,
        [string]$DefaultNotes
    )
    $defaultVersionValue = $DefaultVersion
    $defaultUrlValue = $DefaultUrl
    $defaultNotesValue = $DefaultNotes

    if (Test-Path -Path $ManifestPath) {
        try {
            # 使用 UTF-8 读取，避免中文被错误解码
            $raw = Get-Content -Path $ManifestPath -Raw -Encoding UTF8
            $obj = $raw | ConvertFrom-Json -ErrorAction Stop
        } catch {
            Write-Error "manifest.json 格式无效：$ManifestPath"
            exit 1
        }
        $existing = [ordered]@{}
        foreach ($prop in $obj.PSObject.Properties) {
            $existing[$prop.Name] = $prop.Value
        }

        if ($existing.Contains("version")) {
            $defaultVersionValue = $existing["version"]
        }
        if ($existing.Contains("url")) {
            $defaultUrlValue = $existing["url"]
        }
        if ($existing.Contains("notes")) {
            $defaultNotesValue = $existing["notes"]
        }

        $ordered = [ordered]@{}
        foreach ($key in @("version", "url", "sha256", "size", "notes")) {
            if ($existing.Contains($key)) {
                $ordered[$key] = $existing[$key]
                continue
            }
            if ($key -eq "version") {
                $ordered[$key] = $defaultVersionValue
            } elseif ($key -eq "url") {
                $ordered[$key] = $defaultUrlValue
            } elseif ($key -eq "notes") {
                $ordered[$key] = $defaultNotesValue
            } else {
                $ordered[$key] = ""
            }
        }

        foreach ($key in $existing.Keys) {
            if (-not $ordered.Contains($key)) {
                $ordered[$key] = $existing[$key]
            }
        }
        return $ordered
    }

    return [ordered]@{
        version = $defaultVersionValue
        url     = $defaultUrlValue
        sha256  = ""
        size    = ""
        notes   = $defaultNotesValue
    }
}

function Write-ManifestFile {
    <#
    函数名：Write-ManifestFile
    功能作用：将 manifest 数据写入 JSON 文件（UTF-8 无 BOM）。
    参数意义：
      - Manifest: manifest 数据对象。
      - OutputPath: 输出文件路径。
    返回值：无
    #>
    param(
        [Parameter(Mandatory = $true)]$Manifest,
        [Parameter(Mandatory = $true)][string]$OutputPath
    )
    # 将对象序列化为 JSON
    $json = $Manifest | ConvertTo-Json -Depth 4
    # 使用 UTF-8 无 BOM 写入，避免 JSON 解析失败
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($OutputPath, $json + "`r`n", $utf8NoBom)
}

# 以脚本所在目录为基准定位 EXE 和输出文件
$baseDir = $PSScriptRoot
if (-not $baseDir) {
    $baseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
}

$exePath = Join-Path $baseDir $ExeName
if (-not (Test-Path -Path $exePath)) {
    Write-Error "未找到可执行文件：$exePath"
    exit 1
}

$outputPath = Join-Path $baseDir $Output
$manifest = Read-ManifestFile -ManifestPath $outputPath -DefaultVersion $Version -DefaultUrl $Url -DefaultNotes $Notes
$hashInfo = Get-ExeHashInfo -ExePath $exePath
$manifest["sha256"] = $hashInfo.sha256
$manifest["size"] = $hashInfo.size

Write-ManifestFile -Manifest $manifest -OutputPath $outputPath

Write-Host "已更新：$outputPath"
