using System.Diagnostics;
using System.Text;

namespace ModelBrowser.Services;

public sealed record ThumbnailCaptureResult(bool Ok, string Path, long Bytes, int Width, int Height,
    long ElapsedMs, string? Browser, string? Error, string? LogTail);

/// <summary>
/// Renders a page in headless Chrome/Edge and saves a screenshot. The page is
/// the same three.js viewer used for browsing, so thumbnails look like the viewer.
/// </summary>
public static class ThumbnailService
{
    public static async Task<ThumbnailCaptureResult> CaptureAsync(string url, string outputPng, string workDir,
        int width, int height, int budgetMs, int timeoutMs, CancellationToken cancellationToken = default)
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
        Directory.CreateDirectory(profile);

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
                     "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
                     "--force-device-scale-factor=1", "--no-first-run", "--no-default-browser-check",
                     "--user-data-dir=" + profile,
                     "--window-size=" + width + "," + height,
                     "--virtual-time-budget=" + budgetMs,
                     "--screenshot=" + tmpPng,
                     url,
                 })
            psi.ArgumentList.Add(a);

        using var proc = new Process { StartInfo = psi };
        var stdout = new StringBuilder();
        var stderr = new StringBuilder();
        proc.OutputDataReceived += (_, e) => { if (e.Data != null) lock (stdout) stdout.AppendLine(e.Data); };
        proc.ErrorDataReceived += (_, e) => { if (e.Data != null) lock (stderr) stderr.AppendLine(e.Data); };

        string? error = null;
        try
        {
            if (!proc.Start())
                return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, browser,
                    "浏览器进程启动失败", null);
            proc.BeginOutputReadLine();
            proc.BeginErrorReadLine();

            using var killOnCancel = cancellationToken.Register(() =>
            {
                try { if (!proc.HasExited) proc.Kill(entireProcessTree: true); } catch { /* ignore */ }
            });
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
            cts.CancelAfter(timeoutMs);
            try
            {
                await proc.WaitForExitAsync(cts.Token);
            }
            catch (OperationCanceledException)
            {
                error = cancellationToken.IsCancellationRequested
                    ? "已取消"
                    : "截图超时（" + (timeoutMs / 1000) + " 秒）";
                try { if (!proc.HasExited) proc.Kill(entireProcessTree: true); } catch { }
                try { proc.WaitForExit(3000); } catch { }
            }
            if (error is null && proc.ExitCode != 0)
                error = "浏览器退出码 " + proc.ExitCode;
        }
        catch (Exception ex)
        {
            error = "启动浏览器失败：" + ex.Message;
        }
        finally
        {
            try { if (!proc.HasExited) proc.Kill(entireProcessTree: true); } catch { }
        }

        try { Directory.Delete(profile, recursive: true); } catch { }

        var logTail = JoinTail(stdout, stderr);
        if (error != null)
        {
            try { if (File.Exists(tmpPng)) File.Delete(tmpPng); } catch { }
            return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, browser, error, logTail);
        }
        if (!File.Exists(tmpPng) || new FileInfo(tmpPng).Length == 0)
        {
            error = "浏览器没有生成截图文件";
            try { if (File.Exists(tmpPng)) File.Delete(tmpPng); } catch { }
            return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, browser, error, logTail);
        }

        try
        {
            var staged = outputPng + ".new";
            File.Copy(tmpPng, staged, overwrite: true);
            File.Move(staged, outputPng, overwrite: true);
            try { File.Delete(tmpPng); } catch { }
            var (w, h) = ReadPngSize(outputPng);
            return new ThumbnailCaptureResult(true, outputPng, new FileInfo(outputPng).Length,
                w, h, sw.ElapsedMilliseconds, browser, null, null);
        }
        catch (Exception ex)
        {
            error = "保存截图失败：" + ex.Message;
            try { if (File.Exists(tmpPng)) File.Delete(tmpPng); } catch { }
            return new ThumbnailCaptureResult(false, outputPng, 0, 0, 0, sw.ElapsedMilliseconds, browser, error, logTail);
        }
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
