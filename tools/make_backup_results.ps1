# G1 final demo: produce every backup result in one go (Windows PowerShell, in the project folder).
#
#   powershell -ExecutionPolicy Bypass -File tools\make_backup_results.ps1
#
# Needs: data\demo_store\runs\final_static_1 (and final_moves_1 if you have it). For the S5 model comparison,
# Ollama must be running with qwen2.5:3b and qwen2.5:7b pulled; without it, only the rule parser is compared.
# Everything is copied to G1_backup_results\ and zipped as G1_backup_results.zip.

$ErrorActionPreference = "Continue"
$py = ".\.venv\Scripts\python.exe"
$out = "G1_backup_results"
New-Item -ItemType Directory -Force -Path $out | Out-Null
$log = "$out\run_log.txt"
"G1 backup results  $(Get-Date -Format 'yyyy-MM-dd HH:mm')  on $env:COMPUTERNAME" | Out-File -Encoding utf8 $log

function Step($title, $cmd) {
    Write-Host "`n=== $title ===" -ForegroundColor Cyan
    "`n=== $title ===" | Out-File -Append -Encoding utf8 $log
    & $py @cmd 2>&1 | Tee-Object -Variable o | Write-Host
    $o | Out-File -Append -Encoding utf8 $log
}

Step "S3 objects in final_static_1" @("-m", "src.evaluation.s3_missing_objects", "--run", "data\demo_store\runs\final_static_1", "--expect", "game controller", "bottle", "cup", "smartphone", "egg", "mouse")
if (Test-Path "data\demo_store\runs\final_moves_1") {
    Step "S3 objects in final_moves_1" @("-m", "src.evaluation.s3_missing_objects", "--run", "data\demo_store\runs\final_moves_1", "--expect", "game controller", "bottle", "cup", "smartphone", "egg", "mouse")
}
Step "S2 mask vs box (overlays)" @("-m", "src.evaluation.s2_mask_box_check", "--run", "data\demo_store\runs\final_static_1", "--images", "4")
Step "S4 five left/right tests" @("-m", "src.evaluation.s4_left_right_tests", "--run", "data\demo_store\runs\final_static_1")

$models = @()
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    $list = (ollama list) -join "`n"
    foreach ($m in @("qwen2.5:3b", "qwen2.5:7b")) { if ($list -match [regex]::Escape($m)) { $models += $m } }
}
if ($models.Count -gt 0) {
    Step "S5 20 questions: rules vs $($models -join ' vs ')" (@("-m", "src.evaluation.s5_model_compare", "--run", "data\demo_store\runs\final_static_1", "--models") + $models)
} else {
    Write-Host "Ollama or the models are missing: S5 compares the rule parser only (install Ollama, then: ollama pull qwen2.5:3b; ollama pull qwen2.5:7b)" -ForegroundColor Yellow
    Step "S5 20 questions: rules only" @("-m", "src.evaluation.s5_model_compare", "--run", "data\demo_store\runs\final_static_1")
}

Copy-Item -Recurse -Force "eval\results\s2\mask_box_final_static_1" "$out\S2_mask_box_final_static_1" -ErrorAction SilentlyContinue
Copy-Item -Force "eval\results\s3\missing_objects_final_*.csv" "$out\" -ErrorAction SilentlyContinue
Copy-Item -Force "eval\results\s4\left_right_5_tests.csv" "$out\S4_left_right_5_tests.csv" -ErrorAction SilentlyContinue
Copy-Item -Recurse -Force "eval\results\s5\model_compare" "$out\S5_model_compare" -ErrorAction SilentlyContinue
Copy-Item -Force "data\demo_store\runs\final_static_1\twin_labels.json" "$out\twin_labels_final_static_1.json" -ErrorAction SilentlyContinue
"`nWindows: $((Get-CimInstance Win32_OperatingSystem).Caption)  Python: $(& $py --version)" | Out-File -Append -Encoding utf8 $log

if (Test-Path "$out.zip") { Remove-Item "$out.zip" }
Compress-Archive -Path "$out\*" -DestinationPath "$out.zip"
Write-Host "`nDone: $out.zip  (send it to the team chat / Claude)" -ForegroundColor Green
