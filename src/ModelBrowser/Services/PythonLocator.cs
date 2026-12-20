using System.Diagnostics;

namespace ModelBrowser.Services;

/// <summary>Finds a working Python 3 interpreter for the conversion scripts.</summary>
public static class PythonLocator
{
    public static string? Find(string? configured)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var candidate in Candidates(configured))
        {
            if (string.IsNullOrWhiteSpace(candidate)) continue;
            string full;
            try { full = Path.GetFullPath(candidate); } catch { continue; }
            if (!seen.Add(full)) continue;
            if (Test(full)) return full;
        }
        return null;
    }

    private static IEnumerable<string> Candidates(string? configured)
    {
        if (!string.IsNullOrWhiteSpace(configured))
            yield return configured.Trim().Trim('"');

        var env = Environment.GetEnvironmentVariable("MODELBROWSER_PYTHON") ?? Environment.GetEnvironmentVariable("P2C_PYTHON");
        if (!string.IsNullOrWhiteSpace(env))
            yield return env.Trim().Trim('"');

        var baseDir = AppContext.BaseDirectory;
        yield return Path.Combine(baseDir, "python", "python.exe");
        yield return Path.Combine(baseDir, "python.exe");

        // WorkBuddy embedded runtime (newest version first).
        var user = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var wbRoot = Path.Combine(user, ".workbuddy", "binaries", "python", "versions");
        if (Directory.Exists(wbRoot))
        {
            string[] dirs;
            try { dirs = Directory.GetDirectories(wbRoot).OrderByDescending(Path.GetFileName).ToArray(); }
            catch { dirs = Array.Empty<string>(); }
            foreach (var d in dirs)
                yield return Path.Combine(d, "python.exe");
        }

        // PATH entries, skipping the Windows Store alias stub.
        var pathVar = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (var dir in pathVar.Split(Path.PathSeparator))
        {
            if (dir.Length == 0) continue;
            if (dir.Contains("WindowsApps", StringComparison.OrdinalIgnoreCase)) continue;
            string exe;
            try { exe = Path.Combine(dir.Trim().Trim('"'), "python.exe"); } catch { continue; }
            if (File.Exists(exe)) yield return exe;
        }

        // Common install roots.
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var roots = new[] { Path.Combine(local, "Programs", "Python"), @"C:\Program Files", @"C:\Program Files (x86)", @"C:\" };
        foreach (var root in roots)
        {
            if (!Directory.Exists(root)) continue;
            IEnumerable<string> dirs;
            try { dirs = Directory.GetDirectories(root, "Python3*").OrderByDescending(Path.GetFileName).ToArray(); }
            catch { continue; }
            foreach (var d in dirs)
                yield return Path.Combine(d, "python.exe");
        }
    }

    public static bool Test(string exe)
    {
        try
        {
            if (!File.Exists(exe)) return false;
            var psi = new ProcessStartInfo(exe)
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
            };
            psi.ArgumentList.Add("-c");
            psi.ArgumentList.Add("import sys; print(sys.version_info[0])");
            psi.Environment.Remove("PYTHONPATH");
            psi.Environment.Remove("PYTHONHOME");
            using var p = Process.Start(psi);
            if (p == null) return false;
            if (!p.WaitForExit(5000))
            {
                try { p.Kill(entireProcessTree: true); } catch { /* ignore */ }
                return false;
            }
            var output = p.StandardOutput.ReadToEnd().Trim();
            _ = p.StandardError.ReadToEnd();
            return p.ExitCode == 0 && output == "3";
        }
        catch
        {
            return false;
        }
    }
}
