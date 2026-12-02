Set FSO = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = FSO.GetParentFolderName(WScript.ScriptFullName)

PyPath = "C:\Users\neros\AppData\Local\Python\bin\python3.14.exe"
If FSO.FileExists(PyPath) Then
    Cmd = """" & PyPath & """ main.py"
Else
    Cmd = "pythonw main.py"
End If

WshShell.Run Cmd, 0, False
