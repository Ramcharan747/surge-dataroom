/*
  Server-side scripts that take commands from a web request. A data room document never needs to
  carry one; finding one means someone is trying to plant it.
*/

rule PHP_Webshell
{
    meta:
        description = "PHP code that runs what a web request sends"
        code = "yara"
    strings:
        $php = "<?php" nocase
        $run = /(eval|assert|system|passthru|shell_exec|exec|popen|proc_open|create_function)\s*\(\s*(base64_decode\s*\(\s*)?\$_(GET|POST|REQUEST|COOKIE|SERVER|FILES)/ nocase
    condition:
        $php and $run
}

rule ASP_Webshell
{
    meta:
        description = "ASP code that runs what a web request sends"
        code = "yara"
    strings:
        $asp = "<%"
        $run1 = /(eval|execute|executeglobal)\s*\(?\s*request(\.form|\.querystring|\.item)?\s*\(/ nocase
        $run2 = /Server\.CreateObject\s*\(\s*["']WScript\.Shell["']\s*\)/ nocase
    condition:
        $asp and any of ($run*)
}

rule JSP_Webshell
{
    meta:
        description = "JSP code that runs what a web request sends"
        code = "yara"
    strings:
        $run = /Runtime\.getRuntime\(\)\.exec\s*\(\s*request\.getParameter/
    condition:
        $run
}
