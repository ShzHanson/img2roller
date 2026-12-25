' img2roller GUI launcher: drop image file(s) onto this script.
' Pure ASCII so it works under any Windows code page; the file NAME stays Chinese.
' Starts the Tk window without a console (pythonw). Optional arguments, for
' example an image path, are passed through to the program.

Option Explicit

Dim sh, fso, here, args, a
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)

args = ""
For Each a In WScript.Arguments
    args = args & " " & """" & a & """"
Next

sh.CurrentDirectory = here
sh.Run """" & here & "\python\pythonw.exe"" -X utf8 -m img2roller.gui" & args, 0, False
