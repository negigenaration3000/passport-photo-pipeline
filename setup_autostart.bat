@echo off
cd /d "%~dp0"
echo Creating Desktop shortcut and Windows Startup auto-launch...
powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $desk = [Environment]::GetFolderPath('Desktop'); $start = [Environment]::GetFolderPath('Startup'); $target = (Get-Command pyw.exe).Source; $repo = (Get-Location).Path; $s1 = $ws.CreateShortcut((Join-Path $desk 'Passport Photo Station.lnk')); $s1.TargetPath = $target; $s1.Arguments = '\"' + (Join-Path $repo 'run_background.pyw') + '\"'; $s1.WorkingDirectory = $repo; $s1.IconLocation = 'shell32.dll,141'; $s1.Description = 'Open Passport Photo Station'; $s1.Save(); $s2 = $ws.CreateShortcut((Join-Path $start 'Passport Photo Station Server.lnk')); $s2.TargetPath = $target; $s2.Arguments = '\"' + (Join-Path $repo 'run_background.pyw') + '\" --no-browser'; $s2.WorkingDirectory = $repo; $s2.Description = 'Auto-start Passport Photo Station server'; $s2.Save(); Write-Output ('Desktop shortcut: ' + $s1.FullName); Write-Output ('Startup shortcut: ' + $s2.FullName)"
echo.
echo Done! Windows will auto-start the app cleanly in the background on every boot,
echo and Dad only has to double-click "Passport Photo Station" on the Desktop.
pause
