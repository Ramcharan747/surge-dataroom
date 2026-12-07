/*
  Programs hidden inside a document. Matched on the raw bytes, on every unpacked part of an
  Office or OpenDocument file, on every decoded PDF stream and on macro source. A data room file
  has no reason to carry a Windows, Linux or macOS program.
  Surge data room rules, written for this repo (not copied from any rule set).
*/

rule Embedded_PE_Executable
{
    meta:
        description = "A Windows program (MZ header whose e_lfanew points at a PE header)"
        code = "exe"
    strings:
        $mz = { 4D 5A }
    condition:
        for any i in (1..#mz) : (
            uint32(@mz[i] + 0x3C) >= 0x40 and uint32(@mz[i] + 0x3C) < 0x400 and
            uint32(@mz[i] + uint32(@mz[i] + 0x3C)) == 0x00004550
        )
}

rule Embedded_ELF_Executable
{
    meta:
        description = "A Linux program (ELF header)"
        code = "exe"
    strings:
        $elf = { 7F 45 4C 46 (01 | 02) (01 | 02) 01 }
    condition:
        for any i in (1..#elf) : (uint16(@elf[i] + 16) >= 1 and uint16(@elf[i] + 16) <= 4)
}

rule Embedded_MachO_Executable
{
    meta:
        description = "A macOS program (Mach-O header, 32 or 64 bit, Intel or ARM)"
        code = "exe"
    strings:
        $m32 = { CE FA ED FE (07 | 0C) 00 00 (00 | 01) }
        $m64 = { CF FA ED FE (07 | 0C) 00 00 01 }
    condition:
        any of them
}
