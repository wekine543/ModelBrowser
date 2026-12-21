using System.Diagnostics;
using System.Text;

namespace ModelBrowser.Services;

public sealed class ConvertProgress
{
    public int Done { get; set; }
    public int Total { get; set; }
    public string Label { get; set; } = "";
}

public sealed class ConvertResult
{
    public bool Success { get; set; }
    public bool Canceled { get; set; }
    public bool TimedOut { get; set; }
    public int ExitCode { get; set; }
    public string OutputDir { get; set; } = "";
    public string? GlbPath { get; set; }
    public long GlbBytes { get; set; }
    public string? Error { get; set; }
    public string LogFile { get; set; } = "";
    public double ElapsedSec { get; set; }
}

/// <summary>
/// Runs p2c_to_obj.py with --glb-only --progress, streams PROGRESS / OUTPUT_DIR lines
/// and enforces both an idle timeout and a hard total timeout. Every path kills the
/// full process tree so a stuck conversion can never linger.
/// </summary>
public static class ConverterRunner
{
    public static async Task<ConvertResult> RunAsync(
        string python, string script, string inputPath, string outRoot,
        AppSettings settings, string logFile,
        Action<ConvertProgress>? onProgress, CancellationToken ct)
    {
        var result = new ConvertResult { LogFile = logFile };
        if (!File.Exists(script))
        {
            result.Error = "找不到转换脚本：" + script;
            return result;
        }

        var psi = new ProcessStartInfo
        {
            FileName = python,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
            WorkingDirectory = AppContext.BaseDirectory,
        };
        psi.ArgumentList.Add("-u");
        psi.ArgumentList.Add(script);
        psi.ArgumentList.Add("--progress");
        psi.ArgumentList.Add("--glb-only");
        psi.ArgumentList.Add(inputPath);
        psi.ArgumentList.Add("--out-root");
        psi.ArgumentList.Add(outRoot);
        psi.ArgumentList.Add("--hair-density");
        psi.ArgumentList.Add(settings.HairDensity.ToString());
        psi.ArgumentList.Add("--hair-points");
        psi.ArgumentList.Add(settings.HairPoints.ToString());
        psi.ArgumentList.Add("--hair-chains");
        psi.ArgumentList.Add(settings.HairChainsMax.ToString());
        psi.ArgumentList.Add("--hair-bones");
        psi.ArgumentList.Add(settings.HairBonesPerChain.ToString());
        if (settings.HairWidth > 0)
        {
            psi.ArgumentList.Add("--hair-width");
            psi.ArgumentList.Add(settings.HairWidth.ToString("0.###", System.Globalization.CultureInfo.InvariantCulture));
        }
        if (settings.MaxTexSize > 0)
        {
            psi.ArgumentList.Add("--max-tex");
            psi.ArgumentList.Add(settings.MaxTexSize.ToString());
        }
        if (!settings.SmoothEdges) psi.ArgumentList.Add("--no-smooth");
        if (!settings.MirrorX) psi.ArgumentList.Add("--no-mirror");
        if (!settings.TexFlip) psi.ArgumentList.Add("--no-tex-flip");

        psi.Environment.Remove("PYTHONPATH");
        psi.Environment.Remove("PYTHONHOME");
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["PYTHONUNBUFFERED"] = "1";
        psi.Environment["PYTHONDONTWRITEBYTECODE"] = "1";

        var logLock = new object();
        StreamWriter? log = null;
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(logFile)!);
            log = new StreamWriter(logFile, append: false, new UTF8Encoding(false)) { AutoFlush = true };
        }
        catch
        {
            log = null;
        }
        void LogLine(string text)
        {
            if (log == null) return;
            lock (logLock)
            {
                try { log.WriteLine(text); } catch { /* logging must never break the job */ }
            }
        }

        var idleSec = Math.Max(10, settings.ConvertIdleTimeoutSec);
        var maxSec = Math.Max(30, settings.ConvertMaxTimeoutSec);
        var sw = Stopwatch.StartNew();
        LogLine("# convert " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " python=" + python);
        LogLine("# input=" + inputPath);
        LogLine("# outRoot=" + outRoot + " idleSec=" + idleSec + " maxSec=" + maxSec);
        LogLine("# args=" + string.Join(" ", psi.ArgumentList));

        using var proc = new Process { StartInfo = psi };
        try
        {
            if (!proc.Start())
            {
                result.Error = "无法启动 Python 转换进程";
                return result;
            }
        }
        catch (Exception ex)
        {
            result.Error = "无法启动 Python：" + ex.Message;
            LogLine("# start failed: " + ex.Message);
            log?.Dispose();
            return result;
        }

        long lastActivityTicks = DateTime.UtcNow.Ticks;
        void Touch() => Interlocked.Exchange(ref lastActivityTicks, DateTime.UtcNow.Ticks);

        string? timeoutReason = null;
        void KillTree()
        {
            try { if (!proc.HasExited) proc.Kill(entireProcessTree: true); } catch { /* already gone */ }
        }

        using var cancelReg = ct.Register(() =>
        {
            LogLine("# cancel requested");
            KillTree();
        });

        var errorTail = new Queue<string>();
        var outTail = new Queue<string>();

        var outTask = Task.Run(async () =>
        {
            try
            {
                while (await proc.StandardOutput.ReadLineAsync() is { } line)
                {
                    Touch();
                    if (line.StartsWith("PROGRESS\t", StringComparison.Ordinal))
                    {
                        var p = line.Split('\t');
                        if (p.Length >= 4 && int.TryParse(p[1], out var done) && int.TryParse(p[2], out var total))
                        {
                            var label = string.Join("\t", p, 3, p.Length - 3);
                            try { onProgress?.Invoke(new ConvertProgress { Done = done, Total = total, Label = label }); }
                            catch { /* progress callback must not kill the reader */ }
                            continue;
                        }
                    }
                    if (line.StartsWith("OUTPUT_DIR\t", StringComparison.Ordinal))
                    {
                        result.OutputDir = line["OUTPUT_DIR\t".Length..].Trim();
                        LogLine(line);
                        continue;
                    }
                    LogLine(line);
                    outTail.Enqueue(line);
                    if (outTail.Count > 8) outTail.Dequeue();
                }
            }
            catch { /* stream closed */ }
        });

        var errTask = Task.Run(async () =>
        {
            try
            {
                while (await proc.StandardError.ReadLineAsync() is { } line)
                {
                    Touch();
                    if (line.Length == 0) continue;
                    LogLine("[stderr] " + line);
                    lock (errorTail)
                    {
                        errorTail.Enqueue(line);
                        if (errorTail.Count > 8) errorTail.Dequeue();
                    }
                }
            }
            catch { /* stream closed */ }
        });

        // Watchdog: idle (no stdout/stderr at all) and hard wall-clock limits.
        using var wdCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        var wdTask = Task.Run(async () =>
        {
            while (!wdCts.IsCancellationRequested)
            {
                try { await Task.Delay(200, wdCts.Token); }
                catch (OperationCanceledException) { break; }
                if (proc.HasExited) break;
                var idle = (DateTime.UtcNow - new DateTime(Volatile.Read(ref lastActivityTicks), DateTimeKind.Utc)).TotalSeconds;
                var elapsed = sw.Elapsed.TotalSeconds;
                string? reason = null;
                if (idle > idleSec) reason = "转换超过 " + idleSec + " 秒没有任何输出，已中止（可调大设置中的无进度超时）";
                else if (elapsed > maxSec) reason = "转换超过最长时限（" + maxSec + " 秒），已中止";
                if (reason != null)
                {
                    if (Interlocked.CompareExchange(ref timeoutReason, reason, null) == null)
                    {
                        LogLine("# timeout: " + reason);
                        KillTree();
                    }
                    break;
                }
            }
        });

        try
        {
            var exitTask = proc.WaitForExitAsync(CancellationToken.None);
            await exitTask.WaitAsync(TimeSpan.FromSeconds(maxSec + 15));
        }
        catch (TimeoutException)
        {
            LogLine("# process exceeded hard wait after max timeout, forcing stop");
            KillTree();
            try { await proc.WaitForExitAsync(CancellationToken.None).WaitAsync(TimeSpan.FromSeconds(5)); } catch { /* give up waiting */ }
        }
        catch { /* ignore */ }

        wdCts.Cancel();
        try { await Task.WhenAny(wdTask, Task.Delay(2000)); } catch { /* ignore */ }
        try { await Task.WhenAny(Task.WhenAll(outTask, errTask), Task.Delay(3000)); } catch { /* ignore */ }

        var exitCode = -1;
        try { exitCode = proc.ExitCode; } catch { /* may be unavailable */ }
        result.ExitCode = exitCode;
        result.ElapsedSec = sw.Elapsed.TotalSeconds;

        if (timeoutReason != null)
        {
            result.TimedOut = true;
            result.Error = timeoutReason;
        }
        else if (ct.IsCancellationRequested)
        {
            result.Canceled = true;
            result.Error = "已取消";
        }
        else if (exitCode != 0)
        {
            string? line = null;
            lock (errorTail) { if (errorTail.Count > 0) line = errorTail.LastOrDefault(l => !string.IsNullOrWhiteSpace(l)); }
            if (string.IsNullOrWhiteSpace(line) && exitCode > 0)
            {
                foreach (var l in outTail.Reverse())
                    if (!string.IsNullOrWhiteSpace(l)) { line = l; break; }
            }
            result.Error = string.IsNullOrWhiteSpace(line) ? "转换脚本退出码 " + exitCode : line.Trim();
        }
        else
        {
            if (string.IsNullOrWhiteSpace(result.OutputDir) || !Directory.Exists(result.OutputDir))
            {
                result.Error = "转换脚本没有报告有效的输出目录";
            }
            else
            {
                try
                {
                    var glbs = Directory.GetFiles(result.OutputDir, "*.glb", SearchOption.TopDirectoryOnly);
                    if (glbs.Length == 0)
                    {
                        result.Error = "转换完成但没有找到 GLB 文件";
                    }
                    else
                    {
                        var glb = glbs[0];
                        var len = new FileInfo(glb).Length;
                        if (len <= 0)
                        {
                            result.Error = "生成的 GLB 文件为空";
                        }
                        else
                        {
                            result.GlbPath = glb;
                            result.GlbBytes = len;
                            result.Success = true;
                        }
                    }
                }
                catch (Exception ex)
                {
                    result.Error = "检查转换输出失败：" + ex.Message;
                }
            }
        }

        LogLine("# exit=" + exitCode + " elapsed=" + result.ElapsedSec.ToString("F1") + "s success=" + result.Success +
                (result.Error != null ? " error=" + result.Error : ""));
        lock (logLock)
        {
            try { log?.Dispose(); } catch { /* ignore */ }
            log = null;
        }
        return result;
    }
}
