# Render: vhs demo/demo.tape
Output demo/demo.mp4
Output demo/demo.gif

Set Shell "bash"
Set FontSize 16
Set Width 1250
Set Height 1150
Set Padding 16
Set Theme "Dracula"
Set TypingSpeed 35ms
Set WaitTimeout 30s

Hide
Type "cd ~/code/kravagent-mcp-demo && source .venv/bin/activate && export PS1='$ ' && python -m agent reset > /dev/null && clear"
Enter
Sleep 2s
Show

Type "# Agent som foreslår én forklart handling per kunde – og bare overleverer til inkasso etter godkjenning"
Enter
Sleep 2.5s

Type "# Én anbefaling per kunde, med bevis og hvorfor alternativene ble valgt bort"
Enter
Sleep 2s
Type "python -m agent run"
Enter
Wait+Screen@30s /\[1\/8\] Bergen/
Sleep 1s

Sleep 4s
Type "g"
Enter
Sleep 1s
Sleep 1.5s
Type "h"
Enter

Sleep 1s
Sleep 4s
Type "g"
Enter
Sleep 1s
Sleep 1.5s
Type "h"
Enter
Sleep 1s
Sleep 2.5s
Type "h"
Enter
Sleep 1s
Sleep 1.5s
Type "h"
Enter
Sleep 1s
Sleep 2.5s
Type "a"
Enter
Sleep 1s
Sleep 1.5s
Type "h"
Enter
Sleep 1s
Sleep 4s

Type "clear"
Enter
Type "# Mocken simulerer tid – kravet har fått inkassovarsel"
Enter
Sleep 3s
Type "python -m agent status"
Enter
Sleep 5s

Type "# Ekte server: bytt transport og verktøynavn i config.toml – resten står urørt"
Enter
Sleep 4s
