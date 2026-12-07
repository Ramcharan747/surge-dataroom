/*
  PDF exploits. Plain scripts, launch actions and attachments are removed from every PDF anyway
  (pipeline.clean_pdf) and are not a reason to hold; these rules hold the patterns that only
  exploit code uses: heap sprays, the reader functions behind known exploits, and obfuscated script
  that unpacks itself. A launch action, even of cmd.exe, is removed and flagged, not held (Ram's
  brief: PDF actions are neutralised); a program attached to the PDF is held by executables.yar.
*/

rule PDF_JS_Heap_Spray
{
    meta:
        description = "PDF script building a heap spray (unescape of %u-encoded shellcode)"
        code = "yara"
    strings:
        $u = /unescape\s*\(\s*["']%u[0-9a-fA-F]{4}%u[0-9a-fA-F]{4}/
        $nop = /%u0c0c%u0c0c|%u9090%u9090|%u0a0a%u0a0a/ nocase
    condition:
        any of them
}

rule PDF_JS_Known_Exploit_Calls
{
    meta:
        description = "PDF script calling reader functions used by known exploits"
        code = "yara"
    strings:
        $a = "Collab.collectEmailInfo"
        $b = "Collab.getIcon"
        $c = /util\.printf\s*\(\s*["']%[0-9]{4,}/
        $d = "media.newPlayer(null)"
        $e = "spell.customDictionaryOpen"
        $f = /getAnnots\s*\(\s*\{?\s*nPage\s*:\s*0/
        $g = "doc.syncAnnotScan"
    condition:
        any of them
}

rule PDF_JS_Self_Unpacking
{
    meta:
        description = "PDF script that unpacks and runs hidden code"
        code = "yara"
    strings:
        $e1 = /eval\s*\(\s*unescape\s*\(/
        $e2 = /eval\s*\(\s*String\.fromCharCode\s*\(\s*\d+\s*(,\s*\d+\s*){30,}/
        $e3 = /\.replace\s*\(\s*\/[^\/]{1,20}\/g\s*,\s*["']["']\s*\)\s*\)\s*;?\s*eval/
    condition:
        any of them
}
