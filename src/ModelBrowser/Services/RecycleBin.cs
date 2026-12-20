using System.Runtime.InteropServices;

namespace ModelBrowser.Services;

/// <summary>Sends a file or folder to the Windows Recycle Bin (never a hard delete).</summary>
public static class RecycleBin
{
    private const uint FO_DELETE = 3;
    private const ushort FOF_SILENT = 0x0004;
    private const ushort FOF_NOCONFIRMATION = 0x0010;
    private const ushort FOF_ALLOWUNDO = 0x0040;
    private const ushort FOF_NOERRORUI = 0x0400;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct SHFILEOPSTRUCT
    {
        public IntPtr hwnd;
        public uint wFunc;
        [MarshalAs(UnmanagedType.LPWStr)] public string pFrom;
        [MarshalAs(UnmanagedType.LPWStr)] public string? pTo;
        public ushort fFlags;
        [MarshalAs(UnmanagedType.Bool)] public bool fAnyOperationsAborted;
        public IntPtr hNameMappings;
        [MarshalAs(UnmanagedType.LPWStr)] public string? lpszProgressTitle;
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SHFileOperation(ref SHFILEOPSTRUCT lpFileOp);

    public static bool TryMoveToRecycleBin(string path, out string error)
    {
        error = "";
        try
        {
            var full = Path.GetFullPath(path);
            if (!Directory.Exists(full) && !File.Exists(full))
            {
                error = "要删除的路径不存在";
                return false;
            }
            var op = new SHFILEOPSTRUCT
            {
                hwnd = IntPtr.Zero,
                wFunc = FO_DELETE,
                pFrom = full + "\0",
                pTo = null,
                fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI,
            };
            var rc = SHFileOperation(ref op);
            if (rc != 0)
            {
                error = "送入回收站失败（错误码 " + rc + "）";
                return false;
            }
            if (op.fAnyOperationsAborted)
            {
                error = "送入回收站被中止";
                return false;
            }
            return true;
        }
        catch (Exception ex)
        {
            error = "送入回收站失败：" + ex.Message;
            return false;
        }
    }
}
