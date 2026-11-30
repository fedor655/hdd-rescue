# Marks a file as sparse (FSCTL_SET_SPARSE) using a handle opened with FILE_WRITE_ATTRIBUTES only,
# which is not subject to sharing modes, so it works while another process has the file open.
# Existing data is not changed; future writes past a gap no longer force NTFS to zero-fill it.
param([Parameter(Mandatory)][string]$Path)
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class SparseUtil {
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern SafeFileHandle CreateFileW(string name, uint access, uint share, IntPtr sa,
        uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool DeviceIoControl(SafeFileHandle h, uint code, IntPtr inBuf, uint inSize,
        IntPtr outBuf, uint outSize, out uint returned, IntPtr overlapped);
}
'@
$FILE_WRITE_ATTRIBUTES = 0x100; $SHARE_ALL = 7; $OPEN_EXISTING = 3; $FSCTL_SET_SPARSE = 0x000900C4
$h = [SparseUtil]::CreateFileW($Path, $FILE_WRITE_ATTRIBUTES, $SHARE_ALL, [IntPtr]::Zero, $OPEN_EXISTING, 0, [IntPtr]::Zero)
if ($h.IsInvalid) { "open failed, error $([Runtime.InteropServices.Marshal]::GetLastWin32Error())"; exit 1 }
$ret = 0
$ok = [SparseUtil]::DeviceIoControl($h, $FSCTL_SET_SPARSE, [IntPtr]::Zero, 0, [IntPtr]::Zero, 0, [ref]$ret, [IntPtr]::Zero)
$err = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
$h.Close()
"FSCTL_SET_SPARSE ok=$ok error=$err"
