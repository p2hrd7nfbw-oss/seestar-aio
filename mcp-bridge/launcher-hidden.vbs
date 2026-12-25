Rem Starts the Seestar launcher hidden (no window) and keeps its messages in launcher_start.log, so a failure can be read.
Set fso = CreateObject("Scripting.FileSystemObject")
folder = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = folder
py = "py"
If fso.FileExists(folder & "\.venv\Scripts\python.exe") Then py = ".venv\Scripts\python.exe"
sh.Run "cmd /c " & py & " mcp-bridge\launcher.py > launcher_start.log 2>&1", 0, False
