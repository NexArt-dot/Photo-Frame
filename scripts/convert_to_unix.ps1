# Convert all .sh files to Unix line endings
$files = Get-ChildItem -Path "f:\_PhotoFrame" -Filter "*.sh" -Recurse

foreach ($file in $files) {
    Write-Host "Converting $($file.Name) to Unix line endings..."
    
    # Read file content
    $content = Get-Content -Path $file.FullName -Raw
    
    # Convert CRLF to LF
    $unixContent = $content -replace "`r`n", "`n"
    
    # Write back with UTF8 encoding without BOM
    [System.IO.File]::WriteAllText($file.FullName, $unixContent, [System.Text.UTF8Encoding]::new($false))
    
    Write-Host "✅ $($file.Name) converted"
}

Write-Host ""
Write-Host "All .sh files converted to Unix line endings!"
Write-Host "You can now copy them to Raspberry Pi without dos2unix conversion."
