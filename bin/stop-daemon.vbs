' Stop the Gemini profile daemon
' NOTE: keep this file ASCII-only. VBScript reads files using the system ANSI
' code page, so UTF-8 Chinese comments corrupt the script and break CreateObject.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
p = sh.ExpandEnvironmentStrings("%USERPROFILE%\.gemini-profiles\logs\daemon.pid")
If fso.FileExists(p) Then
  pid = Trim(fso.OpenTextFile(p, 1).ReadAll)
  If Len(pid) > 0 Then
    sh.Run "taskkill /PID " & pid & " /F", 0, False
  End If
End If
