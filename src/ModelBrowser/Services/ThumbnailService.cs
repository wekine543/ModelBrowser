using System.Diagnostics;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace ModelBrowser.Services;

public sealed record ThumbnailCaptureResult(bool Ok, string Path, long Bytes, int Width, int Height,
    long ElapsedMs, string? Browser, string? Error, string? LogTail);

/// <summary>
/// Renders a page in headless Chrome/Edge and captures a screenshot once the page
/// reports window.__THUMB_READY. Uses the DevTools protocol so capture happens at
/// the ready moment (no virtual-time budget). Tries the GPU first and falls back
/// to SwiftShader when the GPU path fails.
/// </summary>
public static class ThumbnailService
{
    private static readonly string[][] RenderAttempts =
    {
        new[] { "--use-angle=d3d11", "--ignore-gpu-blocklist", "--enable-unsafe-swiftshader" },
        new[] { "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist" },
    };

    public static async Task<ThumbnailCaptureResult> CaptureAsync(string url, string outputPng, string workDir,
        int width, int height, int timeoutMs, CancellationToken cancellationToken = default)
    {
        var sw = Stopwatch.StartNew();
        var browser = BrowserLocator.Find(AppSettingsStore.Current.BrowserPath);
        if (browser is null)
            return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, null,
                "未找到 Chrome 或 Edge", null);

        try
        {
            Directory.CreateDirectory(workDir);
        }
        catch (Exception ex)
        {
            return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, browser,
                "创建临时目录失败：" + ex.Message, null);
        }
        var outDir = Path.GetDirectoryName(outputPng)!;
        Directory.CreateDirectory(outDir);

        var stamp = Guid.NewGuid().ToString("N")[..8];
        var tmpPng = Path.Combine(workDir, "shot-" + stamp + ".png");
        var profile = Path.Combine(workDir, "prof-" + stamp);

        string? error = null;
        string? logTail = null;
        foreach (var flags in RenderAttempts)
        {
            TryDeleteFile(tmpPng);
            TryDeleteDir(profile);
            try { Directory.CreateDirectory(profile); } catch { /* browser start will report */ }
            var one = await CaptureOnceAsync(browser, flags, url, tmpPng, profile,
                width, height, timeoutMs, cancellationToken);
            error = one.Error;
            logTail = one.LogTail;
            if (error is null && File.Exists(tmpPng) && new FileInfo(tmpPng).Length > 0) break;
            if (error is null) error = "浏览器没有生成截图文件";
            if (cancellationToken.IsCancellationRequested) break;
        }

        TryDeleteDir(profile);

        if (error != null || !File.Exists(tmpPng) || new FileInfo(tmpPng).Length == 0)
        {
            TryDeleteFile(tmpPng);
            return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, browser,
                error ?? "浏览器没有生成截图文件", logTail);
        }

        try
        {
            var staged = outputPng + ".new";
            File.Copy(tmpPng, staged, overwrite: true);
            File.Move(staged, outputPng, overwrite: true);
            TryDeleteFile(tmpPng);
            var (w, h) = ReadPngSize(outputPng);
            return new ThumbnailCaptureResult(true, outputPng, new FileInfo(outputPng).Length,
                w, h, sw.ElapsedMilliseconds, browser, null, null);
        }
        catch (Exception ex)
        {
            error = "保存截图失败：" + ex.Message;
            TryDeleteFile(tmpPng);
            return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, browser, error, logTail);
        }
    }

    private static async Task<(string? Error, string? LogTail)> CaptureOnceAsync(
        string browser, string[] renderFlags, string url, string tmpPng, string profile,
        int width, int height, int timeoutMs, CancellationToken cancellationToken)
    {
        var psi = new ProcessStartInfo
        {
            FileName = browser,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        foreach (var a in new[]
                 {
                     "--headless=new", "--no-proxy-server", "--disable-extensions", "--hide-scrollbars",
                     "--force-device-scale-factor=1", "--no-first-run", "--no-default-browser-check",
                     "--remote-debugging-port=0", "--remote-allow-origins=*",
                     "--user-data-dir=" + profile,
                     "--window-size=" + width + "," + height,
                 })
            psi.ArgumentList.Add(a);
        foreach (var f in renderFlags) psi.ArgumentList.Add(f);
        psi.ArgumentList.Add("about:blank");

        using var proc = new Process { StartInfo = psi };
        var stdout = new StringBuilder();
        var stderr = new StringBuilder();
        proc.OutputDataReceived += (_, e) => { if (e.Data != null) lock (stdout) stdout.AppendLine(e.Data); };
        proc.ErrorDataReceived += (_, e) => { if (e.Data != null) lock (stderr) stderr.AppendLine(e.Data); };

        string? error = null;
        var started = false;
        try
        {
            if (!proc.Start())
                return ("浏览器进程启动失败", null);
            started = true;
            proc.BeginOutputReadLine();
            proc.BeginErrorReadLine();

            using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            cts.CancelAfter(timeoutMs);
            using var killOnCancel = cancellationToken.Register(() =>
            {
                try { if (!proc.HasExited) proc.Kill(entireProcessTree: true); } catch { /* ignore */ }
            });
            try
            {
                var (port, wsPath) = await WaitDevToolsAsync(profile, proc, cts.Token);
                using var cdp = new CdpClient();
                await cdp.ConnectAsync(new Uri("ws://127.0.0.1:" + port + wsPath), cts.Token);

                var created = await cdp.SendAsync("Target.createTarget", new JsonObject
                {
                    ["url"] = "about:blank",
                }, null, cts.Token);
                var targetId = created.GetProperty("targetId").GetString()
                               ?? throw new InvalidOperationException("DevTools 未返回 targetId");
                var attached = await cdp.SendAsync("Target.attachToTarget", new JsonObject
                {
                    ["targetId"] = targetId,
                    ["flatten"] = true,
                }, null, cts.Token);
                var sessionId = attached.GetProperty("sessionId").GetString()
                                ?? throw new InvalidOperationException("DevTools 未返回 sessionId");

                await cdp.SendAsync("Page.enable", null, sessionId, cts.Token);
                await cdp.SendAsync("Emulation.setDeviceMetricsOverride", new JsonObject
                {
                    ["width"] = width,
                    ["height"] = height,
                    ["deviceScaleFactor"] = 1,
                    ["mobile"] = false,
                }, sessionId, cts.Token);
                await cdp.SendAsync("Page.navigate", new JsonObject { ["url"] = url }, sessionId, cts.Token);

                while (true)
                {
                    cts.Token.ThrowIfCancellationRequested();
                    var state = await cdp.SendAsync("Runtime.evaluate", new JsonObject
                    {
                        ["expression"] = "window.__THUMB_READY === true",
                        ["returnByValue"] = true,
                    }, sessionId, cts.Token);
                    if (state.TryGetProperty("result", out var ro) &&
                        ro.TryGetProperty("value", out var val) &&
                        val.ValueKind == JsonValueKind.True)
                        break;
                    await Task.Delay(40, cts.Token);
                }

                // Let the compositor present the last rendered frame before capture.
                await cdp.SendAsync("Runtime.evaluate", new JsonObject
                {
                    ["expression"] = "new Promise(function(r){requestAnimationFrame(function(){setTimeout(function(){r(true);},30);});})",
                    ["awaitPromise"] = true,
                }, sessionId, cts.Token);

                var shot = await cdp.SendAsync("Page.captureScreenshot", new JsonObject
                {
                    ["format"] = "png",
                    ["fromSurface"] = true,
                }, sessionId, cts.Token);
                var b64 = shot.GetProperty("data").GetString();
                if (string.IsNullOrEmpty(b64))
                    throw new InvalidOperationException("DevTools 未返回截图数据");
                await File.WriteAllBytesAsync(tmpPng, Convert.FromBase64String(b64), cts.Token);
            }
            catch (OperationCanceledException)
            {
                error = cancellationToken.IsCancellationRequested
                    ? "已取消"
                    : "截图超时（" + (timeoutMs / 1000) + " 秒）";
            }
            catch (Exception ex)
            {
                error = "截图失败：" + ex.Message;
            }
        }
        catch (Exception ex)
        {
            error = "启动浏览器失败：" + ex.Message;
        }
        finally
        {
            if (started)
            {
                try { if (!proc.HasExited) proc.Kill(entireProcessTree: true); } catch { /* ignore */ }
            }
        }
        return (error, JoinTail(stdout, stderr));
    }

    private static async Task<(int Port, string WsPath)> WaitDevToolsAsync(
        string profile, Process proc, CancellationToken ct)
    {
        var portFile = Path.Combine(profile, "DevToolsActivePort");
        var sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < 30000)
        {
            ct.ThrowIfCancellationRequested();
            if (proc.HasExited)
                throw new InvalidOperationException("浏览器提前退出（退出码 " + proc.ExitCode + "）");
            try
            {
                if (File.Exists(portFile))
                {
                    var lines = await File.ReadAllLinesAsync(portFile, ct);
                    if (lines.Length >= 2 && int.TryParse(lines[0], out var port) && port > 0 &&
                        lines[1].StartsWith("/") )
                        return (port, lines[1]);
                }
            }
            catch (IOException) { /* file may still be written */ }
            await Task.Delay(35, ct);
        }
        throw new TimeoutException("等待浏览器调试端口超时");
    }

    private sealed class CdpClient : IDisposable
    {
        private readonly ClientWebSocket _ws = new();
        private int _nextId;

        public async Task ConnectAsync(Uri uri, CancellationToken ct)
        {
            _ws.Options.KeepAliveInterval = TimeSpan.FromSeconds(20);
            await _ws.ConnectAsync(uri, ct);
        }

        public async Task<JsonElement> SendAsync(string method, JsonObject? param, string? sessionId, CancellationToken ct)
        {
            var id = Interlocked.Increment(ref _nextId);
            var msg = new JsonObject { ["id"] = id, ["method"] = method };
            if (param != null) msg["params"] = param;
            if (sessionId != null) msg["sessionId"] = sessionId;
            var bytes = Encoding.UTF8.GetBytes(msg.ToJsonString());
            await _ws.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text, true, ct);

            var buf = new byte[65536];
            using var ms = new MemoryStream();
            while (true)
            {
                ms.SetLength(0);
                WebSocketReceiveResult r;
                do
                {
                    r = await _ws.ReceiveAsync(new ArraySegment<byte>(buf), ct);
                    if (r.MessageType == WebSocketMessageType.Close)
                        throw new IOException("DevTools 连接已关闭");
                    ms.Write(buf, 0, r.Count);
                } while (!r.EndOfMessage);
                using var doc = JsonDocument.Parse(ms.ToArray());
                var root = doc.RootElement;
                if (!root.TryGetProperty("id", out var idEl) || idEl.GetInt32() != id) continue;
                if (root.TryGetProperty("error", out var err))
                    throw new InvalidOperationException("DevTools " + method + " 失败：" + err);
                return root.TryGetProperty("result", out var res) ? res.Clone() : default;
            }
        }

        public void Dispose()
        {
            try { _ws.Abort(); } catch { /* ignore */ }
            _ws.Dispose();
        }
    }

    private static void TryDeleteFile(string path)
    {
        try { if (File.Exists(path)) File.Delete(path); } catch { }
    }

    private static void TryDeleteDir(string path)
    {
        try { if (Directory.Exists(path)) Directory.Delete(path, recursive: true); } catch { }
    }

    private static string? JoinTail(StringBuilder stdout, StringBuilder stderr)
    {
        var text = (stderr.ToString() + "\n" + stdout.ToString()).Trim();
        if (text.Length == 0) return null;
        return text.Length <= 1200 ? text : text[^1200..];
    }

    private static (int W, int H) ReadPngSize(string path)
    {
        try
        {
            using var fs = File.OpenRead(path);
            Span<byte> head = stackalloc byte[24];
            if (fs.Read(head) < 24) return (0, 0);
            if (head[0] != 0x89 || head[1] != 0x50 || head[2] != 0x4E || head[3] != 0x47) return (0, 0);
            var w = (head[16] << 24) | (head[17] << 16) | (head[18] << 8) | head[19];
            var h = (head[20] << 24) | (head[21] << 16) | (head[22] << 8) | head[23];
            return (w, h);
        }
        catch
        {
            return (0, 0);
        }
    }
}
