/* The industry's anti-virus test file. Held by the second engine too, wherever it sits: in a
   deflated Office part or a compressed PDF stream, where ClamAV's own EICAR signature, which
   matches only at the start of a file, does not look. */

rule EICAR_Test_File
{
    meta:
        description = "The EICAR anti-virus test file"
        code = "yara"
    strings:
        // the same 68 bytes as the published test string, written in hex so this rule file is not
        // itself flagged by mail and file-sharing virus scanners
        $eicar = { 58 35 4F 21 50 25 40 41 50 5B 34 5C 50 5A 58 35 34 28 50 5E 29 37 43 43 29 37 7D 24 45 49 43 41 52 2D 53 54 41 4E 44 41 52 44 2D 41 4E 54 49 56 49 52 55 53 2D 54 45 53 54 2D 46 49 4C 45 21 24 48 2B 48 2A }
    condition:
        $eicar
}
