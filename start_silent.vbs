Set FSO = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("Scripting.FileSystemObject")
Set Shell = CreateObject("WScript.Shell")
Shell.CurrentDirectory = FSO.GetParentFolderName(WScript.ScriptFullName)

PyPath = Shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Python\bin\python3.14.exe"
If FSO.FileExists(PyPath) Then
    Cmd = """" & PyPath & """ main.py"
Else
    Cmd = "pythonw main.py"
End If

Shell.Run Cmd, 0, False
