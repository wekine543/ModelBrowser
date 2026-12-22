using System.Text;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ModelBrowser;

public sealed class MainForm : Form
{
    private readonly LocalServer _server;
    private WebView2 _webView;
    private readonly string _logPath;
    private readonly object _logLock = new();
    private readonly List<string> _pendingPayloads = new();
    private readonly List<string> _startupPaths = new();
    private bool _webReady;
    private int _navRetries;
    private bool _fallbackTried;
    private bool _processCrashed;
    private bool _restarting;
    private string _extraWebArgs = "";

    public MainForm(LocalServer server, string[] args)
    {
        _server = server;
        _logPath = Path.Combine(server.DataRoot, "logs", "shell.log");

        Text = "ModelBrowser 模型浏览器";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(1180, 780);
        MinimumSize = new Size(920, 620);
        BackColor = Color.FromArgb(14, 16, 20);
        AllowDrop = true;

        foreach (var a in args)
        {
            if (string.IsNullOrWhiteSpace(a) || a.StartsWith("--", StringComparison.Ordinal)) continue;
            try { _startupPaths.Add(Path.GetFullPath(a)); } catch { /* ignore bad args */ }
        }

        _webView = CreateWebViewControl();

        DragEnter += OnDragEnter;
        DragOver += OnDragOver;
        DragDrop += OnDragDrop;

        Load += async (_, _) => await InitWebViewAsync();
        FormClosed += (_, _) => Log("closed");
    }

    private WebView2 CreateWebViewControl()
    {
        var view = new WebView2
        {
            Dock = DockStyle.Fill,
            DefaultBackgroundColor = Color.FromArgb(14, 16, 20),
        };
        Controls.Add(view);
        return view;
    }

    private async Task InitWebViewAsync()
    {
        try
        {
            var userData = Path.Combine(_server.DataRoot, "tmp", "webview2");
            Directory.CreateDirectory(userData);
            Log("start version=" + Program.AppVersion + " baseUrl=" + _server.BaseUrl);
            // Never let an inherited HTTP_PROXY route loopback traffic through a proxy.
            // _autoplay-policy lets a motion's background music start with the animation without a click.
            var webViewArgs = "--no-proxy-server --autoplay-policy=no-user-gesture-required";
            var envArgs = Environment.GetEnvironmentVariable("MODELBROWSER_WEBVIEW_ARGS");
            if (!string.IsNullOrWhiteSpace(_extraWebArgs))
            {
                webViewArgs += " " + _extraWebArgs;
            }
            else if (!string.IsNullOrWhiteSpace(envArgs))
            {
                webViewArgs += " " + envArgs;
                _fallbackTried = true;
            }
            if (!string.IsNullOrWhiteSpace(webViewArgs)) Log("webview args: " + webViewArgs);
            var options = new CoreWebView2EnvironmentOptions(webViewArgs);
            var env = await CoreWebView2Environment.CreateAsync(null, userData, options);
            await _webView.EnsureCoreWebView2Async(env);
            _webView.AllowExternalDrop = true;
            var core = _webView.CoreWebView2;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.IsWebMessageEnabled = true;
            core.WebMessageReceived += OnWebMessage;
            core.ProcessFailed += (_, e) =>
            {
                Log("WEBVIEW_PROCESS_FAILED kind=" + e.ProcessFailedKind + " reason=" + e.Reason + " exit=" + e.ExitCode);
                if (e.ProcessFailedKind != CoreWebView2ProcessFailedKind.BrowserProcessExited) _processCrashed = true;
            };
            core.NavigationCompleted += async (_, e) =>
            {
                Log("navigation completed success=" + e.IsSuccess + " status=" + e.WebErrorStatus);
                if (e.IsSuccess) return;
                if (_processCrashed && !_fallbackTried)
                {
                    // Restricted environments (e.g. sandboxed launchers) can kill GPU/renderer
                    // child processes. Retry once with software-safe browser arguments.
                    _fallbackTried = true;
                    Log("webview child processes crashed, restarting with --no-sandbox --disable-gpu");
                    BeginInvoke(new Action(async () => await RestartWebViewAsync("--no-sandbox --disable-gpu")));
                    return;
                }
                if (_navRetries < 3)
                {
                    _navRetries++;
                    await Task.Delay(400);
                    Log("retry navigation " + _navRetries);
                    core.Navigate(_server.BaseUrl);
                }
            };
            var navUrl = _server.BaseUrl;
            foreach (var a in Environment.GetCommandLineArgs())
            {
                if (a.StartsWith("--url=", StringComparison.OrdinalIgnoreCase)) navUrl = a["--url=".Length..];
            }
            Log("navigate " + navUrl);
            core.Navigate(navUrl);
            Log("READY url=" + _server.BaseUrl);
        }
        catch (Exception ex)
        {
            Log("WEBVIEW_INIT_FAILED " + ex.Message);
            MessageBox.Show("WebView2 初始化失败：\n" + ex.Message, "ModelBrowser", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Close();
        }
    }

    private async Task RestartWebViewAsync(string extraArgs)
    {
        if (_restarting) return;
        _restarting = true;
        try
        {
            Log("restarting webview");
            Controls.Remove(_webView);
            try { _webView.Dispose(); } catch { }
            _extraWebArgs = extraArgs;
            _processCrashed = false;
            _webReady = false;
            _navRetries = 0;
            _pendingPayloads.Clear();
            _webView = CreateWebViewControl();
            _ = _webView.Handle; // force native handle creation before EnsureCoreWebView2Async
            _restarting = false;
            await Task.Delay(300);
            await InitWebViewAsync();
        }
        catch (Exception ex)
        {
            _restarting = false;
            Log("restart failed: " + ex.Message);
        }
    }

    // ---------------------------------------------------------------- drop --

    private static string[]? GetDroppedPaths(DragEventArgs e)
    {
        try
        {
            if (e.Data is null || !e.Data.GetDataPresent(DataFormats.FileDrop)) return null;
            return e.Data.GetData(DataFormats.FileDrop) as string[];
        }
        catch
        {
            return null;
        }
    }

    private static string SenderName(object? sender, WebView2 webView) => ReferenceEquals(sender, webView) ? "webview" : "form";

    private void OnDragEnter(object? sender, DragEventArgs e)
    {
        var paths = GetDroppedPaths(e);
        e.Effect = paths is { Length: > 0 } ? DragDropEffects.Copy : DragDropEffects.None;
        Log("dragenter source=" + SenderName(sender, _webView) + " files=" + (paths?.Length ?? 0));
    }

    private void OnDragOver(object? sender, DragEventArgs e)
    {
        var paths = GetDroppedPaths(e);
        e.Effect = paths is { Length: > 0 } ? DragDropEffects.Copy : DragDropEffects.None;
    }

    private void OnDragDrop(object? sender, DragEventArgs e)
    {
        var paths = GetDroppedPaths(e);
        Log("dragdrop source=" + SenderName(sender, _webView) + " files=" + (paths?.Length ?? 0));
        if (paths is { Length: > 0 })
        {
            e.Effect = DragDropEffects.Copy;
            DispatchPaths(paths, "drop");
        }
    }

    private void DispatchPaths(IEnumerable<string> paths, string source)
    {
        var items = new List<object>();
        var logPaths = new List<string>();
        foreach (var raw in paths)
        {
            if (string.IsNullOrWhiteSpace(raw)) continue;
            string full;
            try { full = Path.GetFullPath(raw); } catch { continue; }
            var trimmed = full.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var isDir = Directory.Exists(full);
            var exists = isDir || File.Exists(full);
            long size = 0;
            if (!isDir && exists)
            {
                try { size = new FileInfo(full).Length; } catch { /* ignore */ }
            }
            items.Add(new
            {
                path = full,
                name = Path.GetFileName(trimmed),
                isDir,
                exists,
                size,
            });
            logPaths.Add(full);
        }
        if (items.Count == 0) return;

        var payload = JsonSerializer.Serialize(new { type = "paths", source, items });
        Log("DISPATCH source=" + source + " count=" + items.Count + " | " + string.Join(" | ", logPaths));
        if (_webReady) PostJson(payload);
        else _pendingPayloads.Add(payload);
    }

    private void PostJson(string json)
    {
        try
        {
            _webView.CoreWebView2?.PostWebMessageAsJson(json);
        }
        catch (Exception ex)
        {
            Log("post error: " + ex.Message);
        }
    }

    // ------------------------------------------------------------- messages --

    private void OnWebMessage(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        try
        {
            var raw = e.WebMessageAsJson;
            JsonDocument doc;
            try { doc = JsonDocument.Parse(raw); }
            catch { Log("webmessage invalid json"); return; }
            using (doc)
            {
                if (doc.RootElement.ValueKind == JsonValueKind.String)
                {
                    using var inner = JsonDocument.Parse(doc.RootElement.GetString() ?? "{}");
                    HandleMessage(inner.RootElement, e);
                }
                else
                {
                    HandleMessage(doc.RootElement, e);
                }
            }
        }
        catch (Exception ex)
        {
            Log("webmessage parse error: " + ex.Message);
        }
    }

    private static List<string> ExtractDroppedPaths(CoreWebView2WebMessageReceivedEventArgs e)
    {
        var paths = new List<string>();
        try
        {
            var objects = e.AdditionalObjects;
            if (objects is null) return paths;
            foreach (var obj in objects)
            {
                if (obj is CoreWebView2File file && !string.IsNullOrEmpty(file.Path))
                    paths.Add(file.Path);
                else if (obj is CoreWebView2FileSystemHandle handle && !string.IsNullOrEmpty(handle.Path))
                    paths.Add(handle.Path);
            }
        }
        catch
        {
            // Older runtime without additional-object support: caller falls back to names.
        }
        return paths;
    }

    private void HandleMessage(JsonElement msg, CoreWebView2WebMessageReceivedEventArgs? e = null)
    {
        var type = msg.TryGetProperty("type", out var t) ? t.GetString() : null;
        switch (type)
        {
            case "dropFiles":
                var dropped = e is null ? new List<string>() : ExtractDroppedPaths(e);
                Log("dropFiles count=" + dropped.Count + " | " + string.Join(" | ", dropped));
                if (dropped.Count > 0) DispatchPaths(dropped, "drop");
                else Log("dropFiles had no paths (runtime did not expose CoreWebView2File)");
                break;

            case "ready":
                Log("WEB_READY");
                _webReady = true;
                foreach (var payload in _pendingPayloads) PostJson(payload);
                _pendingPayloads.Clear();
                if (_startupPaths.Count > 0)
                {
                    var args = _startupPaths.ToArray();
                    _startupPaths.Clear();
                    DispatchPaths(args, "args");
                }
                break;

            case "ui":
                var ev = msg.TryGetProperty("event", out var evEl) ? evEl.GetString() : "?";
                var detail = msg.TryGetProperty("detail", out var deEl) ? deEl.GetString() : "";
                Log("UI " + ev + " " + detail);
                break;

            case "pickFiles":
                BeginInvoke(new Action(ShowFilePicker));
                break;

            default:
                Log("message " + msg.GetRawText());
                break;
        }
    }

    private void ShowFilePicker()
    {
        using var dlg = new OpenFileDialog
        {
            Title = "选择模型、VaM 导出或动作",
            Multiselect = true,
            CheckFileExists = true,
            Filter = "支持的导入文件 (*.glb;*.assetbundle;*.p2cm)|*.glb;*.assetbundle;*.p2cm|GLB 模型 (*.glb)|*.glb|VaM 导出 (*.assetbundle)|*.assetbundle|动作文件 (*.p2cm)|*.p2cm|全部文件 (*.*)|*.*",
        };
        if (dlg.ShowDialog(this) == DialogResult.OK)
            DispatchPaths(dlg.FileNames, "picker");
    }

    private void Log(string msg)
    {
        var line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff") + " " + msg;
        lock (_logLock)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(_logPath)!);
                File.AppendAllText(_logPath, line + Environment.NewLine, Encoding.UTF8);
            }
            catch
            {
                // Logging must never crash the shell.
            }
        }
    }
}
