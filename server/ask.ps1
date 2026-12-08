# Sends typed text to the agent, as if you had spoken it:  .\server\ask.ps1 "what are my todos"
param([Parameter(Mandatory)][string]$Text)
$token = (Get-Content "$PSScriptRoot\.env" | Where-Object { $_ -like "WEBNOTE_DEVICE_TOKEN=*" }) -replace "^WEBNOTE_DEVICE_TOKEN=", ""
Invoke-RestMethod -Method Post -Uri http://localhost:8000/v1/ask_text -Headers @{ "X-Device-Token" = $token } -ContentType "application/json" -Body (@{ text = $Text } | ConvertTo-Json) | Select-Object screen, title, body, items, note_id | Format-List
