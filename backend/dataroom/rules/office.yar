/*
  Office droppers. Matched on macro source (olevba unpacks it), on the XML parts of Office files
  and on RTF. A macro on its own is never a reason to hold (it is removed from what outside people
  get and never runs here); a macro that runs on open and fetches or starts something is.
*/

rule VBA_Autorun_Downloader_Or_Launcher
{
    meta:
        description = "Office macro that runs on open and downloads or starts a program"
        code = "macro"
    strings:
        $auto1 = /\b(Sub|Function)\s+(Auto_?Open|AutoExec|AutoNew|AutoClose|Document_Open|Document_New|Document_Close|DocumentOpen|Workbook_Open|Workbook_Activate|Workbook_BeforeClose|Presentation_Open|App_\w+)\b/ nocase
        $dl1 = "URLDownloadToFile" nocase
        $dl2 = /MSXML2\.(Server)?XMLHTTP|WinHttp\.WinHttpRequest|Microsoft\.XMLHTTP/ nocase
        $dl3 = "ADODB.Stream" nocase
        $dl4 = /Net\.WebClient|DownloadString|DownloadFile|Invoke-WebRequest|Start-BitsTransfer/ nocase
        $ex1 = /\bShell\s*\(|\bShell\s+["\w]/ nocase
        $ex2 = "WScript.Shell" nocase
        $ex3 = /powershell|cmd(\.exe)?\s+\/c|mshta|rundll32|regsvr32|certutil|bitsadmin|schtasks/ nocase
        $ex4 = /CreateProcess[AW]?|ShellExecute[AW]?|WinExec|Win32_Process/ nocase
        $ex5 = /CallByName|MacScript|AppleScriptTask/ nocase
    condition:
        $auto1 and any of ($dl*, $ex*)
}

rule XLM_Macro_Sheet_Exec
{
    meta:
        description = "Excel 4.0 macro sheet that runs a program or calls Windows directly"
        code = "macro"
    strings:
        $sheet = /macrosheet|xm:macrosheet|<xm:f>/ nocase
        $exec = /(EXEC|CALL|REGISTER|URLDownloadToFileA?|FOPEN|FWRITE)\s*\(/ nocase
    condition:
        $sheet and $exec
}

rule Office_DDE_Command
{
    meta:
        description = "Office field (DDE) that starts a command interpreter"
        code = "macro"
    strings:
        $dde = /DDE(AUTO)?\b/
        $cmd = /(cmd(\.exe)?|powershell|mshta|rundll32|regsvr32|wscript|cscript|certutil|bitsadmin)/ nocase
    condition:
        for any i in (1..#dde) : ($cmd in (@dde[i]..@dde[i] + 300))
}

rule RTF_Equation_Or_Autolink_Exploit
{
    meta:
        description = "RTF that updates an embedded object on open (Equation Editor and OLE2Link exploits)"
        code = "yara"
    strings:
        $rtf = "{\\rt"
        $upd = "\\objupdate"
        $obj = "\\objdata"
        $eq1 = "Equation.3" nocase
        $eq2 = "4571756174696f6e2e33" nocase
        $link = "4f4c45324c696e6b" nocase
    condition:
        $rtf at 0 and $obj and ($upd or $eq1 or $eq2 or $link)
}
