' Windowless JARVIS launcher for Windows Desktop & Start Menu shortcuts
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
repoDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = repoDir & "\.venv\Scripts\pythonw.exe"
launcher = repoDir & "\scripts\launch_jarvis_windows.py"
If Not fso.FileExists(pyw) Then
    pyw = "pythonw.exe"
End If
shell.CurrentDirectory = repoDir
shell.Run Chr(34) & pyw & Chr(34) & " " & Chr(34) & launcher & Chr(34), 0, False
