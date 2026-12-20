# Render with: vhs assets/demo.tape
Output assets/demo.gif

Set Shell "bash"
Set FontSize 14
Set Width 960
Set Height 540
Set Theme "Catppuccin Mocha"
Set TypingSpeed 45ms

Type "harness --version"
Enter
Sleep 1s

Type "harness init /tmp/apparatus-demo && cd /tmp/apparatus-demo"
Enter
Sleep 1.5s

Type "harness plugin list"
Enter
Sleep 2s

Type 'harness "List the files in this workspace in one sentence."'
Enter
Sleep 6s

Type "harness sessions"
Enter
Sleep 2.5s
