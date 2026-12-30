# 一键使用 XeLaTeX 编译全部正楷（KaiTi）技术手册与优化方案报告
$ErrorActionPreference = 'Stop'
$xe = Get-Command xelatex -ErrorAction SilentlyContinue
if (-not $xe) {
  Write-Host "未检测到 xelatex，请先安装 TeX Live 或 MiKTeX（例如：winget install MiKTeX.MiKTeX），再重新运行本脚本。" -ForegroundColor Yellow
  exit 1
}
Set-Location $PSScriptRoot
foreach ($f in (Get-ChildItem -Filter '*.tex' | Sort-Object Name)) {
  Write-Host ">>> 正在编译 (第1遍): $($f.Name)" -ForegroundColor Cyan
  & xelatex -interaction=nonstopmode $f.Name | Out-Null
  Write-Host ">>> 正在编译 (第2遍生成目录): $($f.Name)" -ForegroundColor Cyan
  & xelatex -interaction=nonstopmode $f.Name | Out-Null
}
Write-Host "全部正楷 LaTeX PDF 编译完成！" -ForegroundColor Green
