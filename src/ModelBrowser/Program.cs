using System.Text;

namespace ModelBrowser;

internal static class Program
{
    public const string AppVersion = "0.4.0-m3";

    [STAThread]
    private static void Main(string[] args)
    {
        ApplicationConfiguration.Initialize();

        var baseDir = AppContext.BaseDirectory;
        var dataRoot = Path.Combine(baseDir, "data");
        var dataArg = false;
        foreach (var a in args)
        {
            if (a.StartsWith("--data=", StringComparison.OrdinalIgnoreCase))
            {
                var custom = a["--data=".Length..].Trim().Trim('"');
                if (custom.Length > 0)
                {
                    dataRoot = Path.GetFullPath(custom);
                    dataArg = true;
                }
            }
        }
        if (!dataArg)
        {
            try
            {
                var settings = AppSettingsStore.Load();
                if (!string.IsNullOrWhiteSpace(settings.DataDir))
                    dataRoot = Path.GetFullPath(settings.DataDir);
            }
            catch
            {
                // Fall back to the exe-adjacent data folder.
            }
        }
        var logsDir = Path.Combine(dataRoot, "logs");
        try
        {
            Directory.CreateDirectory(logsDir);
            var webRoot = Path.Combine(baseDir, "web");
            if (!Directory.Exists(webRoot))
                throw new DirectoryNotFoundException("web folder missing: " + webRoot);

            var server = LocalServer.Start(webRoot, dataRoot, AppVersion);
            try
            {
                Application.Run(new MainForm(server, args));
            }
            finally
            {
                // Let running imports/thumbnail captures stop and kill their child processes.
                try { server.DisposeAsync().AsTask().GetAwaiter().GetResult(); } catch { /* ignore */ }
            }
        }
        catch (Exception ex)
        {
            try
            {
                Directory.CreateDirectory(logsDir);
                File.AppendAllText(Path.Combine(logsDir, "startup-error.log"),
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + ex + Environment.NewLine, Encoding.UTF8);
            }
            catch
            {
                // Nothing else we can do here.
            }
            MessageBox.Show("ModelBrowser 启动失败：\n" + ex.Message, "ModelBrowser", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
