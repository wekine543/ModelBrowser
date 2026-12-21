using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Threading.Channels;

namespace ModelBrowser.Services;

public sealed class DuplicateInfo
{
    public string ModelId { get; set; } = "";
    public string ModelName { get; set; } = "";
}

public sealed class JobProgress
{
    public int Done { get; set; }
    public int Total { get; set; }
    public string Label { get; set; } = "";
}

public sealed class ImportJob
{
    public string Id { get; set; } = "";
    public string Kind { get; set; } = "import"; // import | thumbnail
    public string SourcePath { get; set; } = "";
    public string FileName { get; set; } = "";
    public long Size { get; set; }
    public string Status { get; set; } = "queued"; // queued|converting|importing|duplicate|thumbnail|ready|failed|cancelled
    public string? ModelId { get; set; }
    public string? ModelName { get; set; }
    public string? MotionId { get; set; }
    public string? MotionName { get; set; }
    public DuplicateInfo? Duplicate { get; set; }
    public string? Error { get; set; }
    public string? Warning { get; set; }
    public JobProgress? Progress { get; set; }
    public DateTimeOffset CreatedAt { get; set; }
    public DateTimeOffset UpdatedAt { get; set; }
    public DateTimeOffset? FinishedAt { get; set; }
}

public sealed class JobListResponse
{
    public List<ImportJob> Jobs { get; set; } = new();
    public int Active { get; set; }
}

/// <summary>
/// Import queue for GLB files / VaM .assetbundle exports and the background
/// thumbnail queue. Imports run one at a time in arrival order; thumbnails are
/// captured separately and never block the next import. Jobs live in memory for
/// the current session.
/// </summary>
public sealed class ImportService : IAsyncDisposable
{
    private static readonly Regex JobIdRx = new(@"^[0-9a-f]{8}$", RegexOptions.Compiled);
    private readonly string _dataRoot;
    private readonly LibraryStore _library;
    private readonly MotionStore _motionStore;
    private readonly Func<string> _baseUrl;
    private readonly string _token;
    private readonly Action<string>? _log;
    private readonly object _gate = new();
    private readonly List<JobEntry> _entries = new();
    private readonly Dictionary<string, JobEntry> _byId = new();
    private readonly Channel<string> _importQueue = Channel.CreateUnbounded<string>();
    private readonly Channel<string> _thumbQueue = Channel.CreateUnbounded<string>();
    private readonly CancellationTokenSource _cts = new();
    private readonly Task _importWorker;
    private readonly Task _thumbWorker;

    private sealed class JobEntry
    {
        public ImportJob Job = new();
        public string Conflict = "ask";
        public string? ReplaceModelId;
        public CancellationTokenSource? Cts;
        public string? TempDir;
        public string? GlbPath;
    }

    public ImportService(string dataRoot, LibraryStore library, MotionStore motionStore, Func<string> baseUrl,
        string token, Action<string>? log = null)
    {
        _dataRoot = Path.GetFullPath(dataRoot);
        _library = library;
        _motionStore = motionStore;
        _baseUrl = baseUrl;
        _token = token;
        _log = log;
        Directory.CreateDirectory(Path.Combine(_dataRoot, "tmp"));
        CleanupStaleTemp();
        _importWorker = Task.Run(() => ImportWorkerAsync(_cts.Token));
        _thumbWorker = Task.Run(() => ThumbWorkerAsync(_cts.Token));
    }

    // ------------------------------------------------------------- public --

    public JobListResponse GetJobs()
    {
        lock (_gate)
        {
            var list = _entries.AsEnumerable().Reverse().Select(e => Clone(e.Job)).ToList();
            return new JobListResponse
            {
                Jobs = list,
                Active = list.Count(j => IsActiveStatus(j.Status)),
            };
        }
    }

    private static bool IsActiveStatus(string status) =>
        status is "queued" or "converting" or "importing" or "thumbnail";

    /// <summary>单文件资源包（UnityFS 头）无需配套 .p2c 文件夹即可直接转换。</summary>
    private static bool IsStandaloneAssetBundle(string path)
    {
        try
        {
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            var sig = new byte[8];
            if (fs.Read(sig, 0, 8) != 8) return false;
            return sig[0] == (byte)'U' && sig[1] == (byte)'n' && sig[2] == (byte)'i' && sig[3] == (byte)'t' &&
                   sig[4] == (byte)'y' && sig[5] == (byte)'F' && sig[6] == (byte)'S' && sig[7] == 0;
        }
        catch
        {
            return false;
        }
    }

    public List<ImportJob> EnqueuePaths(IEnumerable<string>? rawPaths, string? conflict = null)
    {
        var mode = string.Equals(conflict, "replace", StringComparison.OrdinalIgnoreCase) ? "replace" : "ask";
        var result = new List<ImportJob>();
        var toQueue = new List<string>();
        lock (_gate)
        {
            foreach (var raw in rawPaths ?? Enumerable.Empty<string>())
            {
                var now = DateTimeOffset.Now;
                var job = new ImportJob
                {
                    Id = NewJobIdLocked(),
                    Kind = "import",
                    CreatedAt = now,
                    UpdatedAt = now,
                };
                var trimmed = (raw ?? "").Trim().Trim('"');
                if (trimmed.Length == 0)
                {
                    MarkFailed(job, "空路径");
                }
                else
                {
                    string full;
                    try { full = Path.GetFullPath(trimmed); } catch { full = trimmed; }
                    job.SourcePath = full;
                    job.FileName = Path.GetFileName(full.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar));
                    if (string.IsNullOrEmpty(job.FileName)) job.FileName = full;

                    if (Directory.Exists(full))
                    {
                        // A dragged ".assetbundle.p2c" folder pairs with its sibling ".assetbundle" file.
                        var dir = full.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                        if (dir.EndsWith(".p2c", StringComparison.OrdinalIgnoreCase))
                        {
                            var stem = dir[..^4];
                            string? bundle = null;
                            if (stem.EndsWith(".assetbundle", StringComparison.OrdinalIgnoreCase) && File.Exists(stem)) bundle = stem;
                            else if (File.Exists(stem + ".assetbundle")) bundle = stem + ".assetbundle";
                            if (bundle != null &&
                                File.Exists(Path.Combine(bundle + ".p2c", "snapshot.p2cn")))
                            {
                                full = Path.GetFullPath(bundle);
                                job.SourcePath = full;
                                job.FileName = Path.GetFileName(full);
                                job.Size = new FileInfo(full).Length;
                                job.Status = "queued";
                                toQueue.Add(job.Id);
                            }
                            else
                            {
                                MarkFailed(job, "文件夹需要和同名的 .assetbundle 放在一起（且 .assetbundle.p2c 里有 snapshot.p2cn）");
                            }
                        }
                        else
                        {
                            MarkFailed(job, "文件夹不支持，请拖入 .glb 或 .assetbundle 文件");
                        }
                    }
                    else if (!File.Exists(full))
                    {
                        MarkFailed(job, "文件不存在：" + job.FileName);
                    }
                    else
                    {
                        job.Size = new FileInfo(full).Length;
                        var ext = Path.GetExtension(full).ToLowerInvariant();
                        if (ext == ".glb")
                        {
                            job.Status = "queued";
                            toQueue.Add(job.Id);
                        }
                        else if (ext == ".assetbundle")
                        {
                            var p2cDir = full + ".p2c";
                            var hasP2c = Directory.Exists(p2cDir) && File.Exists(Path.Combine(p2cDir, "snapshot.p2cn"));
                            if (!hasP2c && !IsStandaloneAssetBundle(full))
                            {
                                MarkFailed(job, "找不到同名的 .p2c 导出文件夹，也不是可直接转换的单文件资源包");
                            }
                            else
                            {
                                job.Status = "queued";
                                toQueue.Add(job.Id);
                            }
                        }
                        else if (ext == ".p2cm")
                        {
                            job.Kind = "motion";
                            job.Status = "queued";
                            toQueue.Add(job.Id);
                        }
                        else
                        {
                            MarkFailed(job, "不支持的文件类型：" + (ext.Length > 0 ? ext : "无扩展名") + "（支持 .glb、.assetbundle、.p2cm）");
                        }
                    }
                }
                var entry = new JobEntry { Job = job, Conflict = mode };
                if (job.Status == "queued") entry.Cts = NewJobCts();
                _entries.Add(entry);
                _byId[job.Id] = entry;
                result.Add(Clone(job));
            }
            TrimJobsLocked();
        }
        foreach (var id in toQueue) _importQueue.Writer.TryWrite(id);
        return result;
    }

    /// <summary>Answers a paused duplicate job: "replace" continues into the existing model, "cancel" drops it.</summary>
    public ImportJob? ResolveJob(string jobId, string? action)
    {
        if (string.IsNullOrEmpty(jobId) || !JobIdRx.IsMatch(jobId)) return null;
        bool enqueue = false;
        string? tempToClean = null;
        ImportJob snap;
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return null;
            if (e.Job.Status != "duplicate")
                throw new ArgumentException("任务当前不在等待确认状态");
            var act = (action ?? "").Trim().ToLowerInvariant();
            var now = DateTimeOffset.Now;
            if (act == "replace")
            {
                if (e.Job.Duplicate == null)
                    throw new ArgumentException("任务缺少重复模型信息");
                e.ReplaceModelId = e.Job.Duplicate.ModelId;
                e.Job.Status = "queued";
                e.Job.Duplicate = null;
                e.Job.Error = null;
                e.Job.Warning = null;
                e.Job.UpdatedAt = now;
                if (e.Cts == null || e.Cts.IsCancellationRequested) e.Cts = NewJobCts();
                enqueue = true;
            }
            else if (act == "cancel")
            {
                e.Job.Status = "cancelled";
                e.Job.Error = "已取消导入：库中已存在《" + (e.Job.Duplicate?.ModelName ?? "已有模型") + "》";
                e.Job.Duplicate = null;
                e.Job.UpdatedAt = now;
                e.Job.FinishedAt = now;
                tempToClean = e.TempDir;
                e.TempDir = null;
                e.GlbPath = null;
            }
            else
            {
                throw new ArgumentException("action 需为 replace 或 cancel");
            }
            snap = Clone(e.Job);
        }
        if (tempToClean != null) TryDeleteDir(tempToClean);
        if (enqueue) _importQueue.Writer.TryWrite(jobId);
        return snap;
    }

    /// <summary>Cancels a queued/active job. Active conversions have their Python process tree killed.</summary>
    public ImportJob? CancelJob(string jobId)
    {
        if (string.IsNullOrEmpty(jobId) || !JobIdRx.IsMatch(jobId)) return null;
        string? tempToClean = null;
        ImportJob snap;
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return null;
            var status = e.Job.Status;
            if (status is "ready" or "failed" or "cancelled")
                throw new ArgumentException("任务已结束，无法取消");
            if (status is "queued" or "duplicate")
            {
                FinishCancelledLocked(e);
                tempToClean = e.TempDir;
                e.TempDir = null;
                e.GlbPath = null;
            }
            else
            {
                try { e.Cts?.Cancel(); } catch { /* ignore */ }
                if (e.Job.Status != "cancelled")
                {
                    e.Job.UpdatedAt = DateTimeOffset.Now;
                }
            }
            snap = Clone(e.Job);
        }
        if (tempToClean != null) TryDeleteDir(tempToClean);
        _log?.Invoke("job " + jobId + " cancel requested");
        return snap;
    }

    /// <summary>Re-queues a failed or cancelled job.</summary>
    public ImportJob? RetryJob(string jobId)
    {
        if (string.IsNullOrEmpty(jobId) || !JobIdRx.IsMatch(jobId)) return null;
        ImportJob snap;
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return null;
            if (e.Job.Status is not ("failed" or "cancelled"))
                throw new ArgumentException("只有失败或已取消的任务可以重试");
            if (e.Job.Kind == "thumbnail" && string.IsNullOrEmpty(e.Job.ModelId))
                throw new ArgumentException("任务缺少模型信息，无法重试");
            var now = DateTimeOffset.Now;
            e.Cts = NewJobCts();
            e.TempDir = null;
            e.GlbPath = null;
            e.Job.Status = e.Job.Kind == "thumbnail" ? "thumbnail" : "queued";
            e.Job.Error = null;
            e.Job.Warning = null;
            e.Job.Progress = null;
            e.Job.Duplicate = null;
            e.Job.FinishedAt = null;
            e.Job.UpdatedAt = now;
            if (e.Job.Kind == "thumbnail") _thumbQueue.Writer.TryWrite(jobId);
            else _importQueue.Writer.TryWrite(jobId);
            snap = Clone(e.Job);
        }
        _log?.Invoke("job " + jobId + " retry queued");
        return snap;
    }

    public ImportJob? RegenerateThumbnail(string modelId)
    {
        var summary = _library.GetSummary(modelId);
        if (summary == null) return null;
        var now = DateTimeOffset.Now;
        lock (_gate)
        {
            var job = new ImportJob
            {
                Id = NewJobIdLocked(),
                Kind = "thumbnail",
                FileName = summary.Name,
                Size = summary.Glb?.Bytes ?? 0,
                Status = "thumbnail",
                ModelId = modelId,
                ModelName = summary.Name,
                CreatedAt = now,
                UpdatedAt = now,
            };
            var entry = new JobEntry { Job = job, Cts = NewJobCts() };
            _entries.Add(entry);
            _byId[job.Id] = entry;
            TrimJobsLocked();
            _thumbQueue.Writer.TryWrite(job.Id);
            return Clone(job);
        }
    }

    public bool HasActiveForModel(string modelId)
    {
        lock (_gate)
        {
            return _entries.Any(e => string.Equals(e.Job.ModelId, modelId, StringComparison.Ordinal) &&
                                     IsActiveStatus(e.Job.Status));
        }
    }

    // ------------------------------------------------------------ workers --

    private async Task ImportWorkerAsync(CancellationToken ct)
    {
        try
        {
            await foreach (var jobId in _importQueue.Reader.ReadAllAsync(ct))
            {
                if (ct.IsCancellationRequested) break;
                var jobCt = GetJobToken(jobId, ct);
                if (jobCt.IsCancellationRequested)
                {
                    FinishCancelled(jobId);
                    CleanupTempIfDone(jobId);
                    continue;
                }
                try
                {
                    await ProcessImportAsync(jobId, jobCt);
                }
                catch (OperationCanceledException)
                {
                    if (ct.IsCancellationRequested) break;
                    FinishCancelled(jobId);
                    _log?.Invoke("job " + jobId + " cancelled");
                }
                catch (Exception ex)
                {
                    if (ct.IsCancellationRequested) break;
                    if (jobCt.IsCancellationRequested) FinishCancelled(jobId);
                    else Fail(jobId, "导入失败：" + ex.Message);
                    _log?.Invoke("job " + jobId + " crashed: " + ex);
                }
                finally
                {
                    CleanupTempIfDone(jobId);
                }
            }
        }
        catch (OperationCanceledException) { /* shutting down */ }
    }

    private async Task ThumbWorkerAsync(CancellationToken ct)
    {
        try
        {
            await foreach (var jobId in _thumbQueue.Reader.ReadAllAsync(ct))
            {
                if (ct.IsCancellationRequested) break;
                var jobCt = GetJobToken(jobId, ct);
                if (jobCt.IsCancellationRequested)
                {
                    FinishCancelled(jobId);
                    CleanupTempIfDone(jobId);
                    continue;
                }
                try
                {
                    var snap = Snapshot(jobId);
                    if (snap == null) continue;
                    if (string.IsNullOrEmpty(snap.ModelId))
                    {
                        ThumbFail(jobId, "缩略图生成失败：缺少模型 id");
                        continue;
                    }
                    await ProcessThumbAsync(jobId, snap.ModelId, snap.Kind, jobCt);
                }
                catch (OperationCanceledException)
                {
                    if (ct.IsCancellationRequested) break;
                    FinishCancelled(jobId);
                    _log?.Invoke("thumb job " + jobId + " cancelled");
                }
                catch (Exception ex)
                {
                    if (ct.IsCancellationRequested) break;
                    if (jobCt.IsCancellationRequested) FinishCancelled(jobId);
                    else ThumbFail(jobId, "缩略图生成失败：" + ex.Message);
                    _log?.Invoke("thumb job " + jobId + " crashed: " + ex);
                }
                finally
                {
                    CleanupTempIfDone(jobId);
                }
            }
        }
        catch (OperationCanceledException) { /* shutting down */ }
    }

    private async Task ProcessImportAsync(string jobId, CancellationToken ct)
    {
        var job = Snapshot(jobId);
        if (job == null) return;
        if (job.Status is not ("queued" or "converting" or "importing")) return;

        ct.ThrowIfCancellationRequested();
        if (!File.Exists(job.SourcePath))
        {
            Fail(jobId, "文件不存在：" + job.FileName);
            return;
        }

        if (job.Kind == "motion" || job.SourcePath.EndsWith(".p2cm", StringComparison.OrdinalIgnoreCase))
        {
            await ProcessMotionImportAsync(jobId, job, ct);
            return;
        }

        var isP2c = job.SourcePath.EndsWith(".assetbundle", StringComparison.OrdinalIgnoreCase);
        var sourceType = isP2c ? "p2c" : "glb";

        string glbPath;
        if (isP2c)
        {
            var converted = await EnsureConvertedAsync(jobId, job, ct);
            if (string.IsNullOrEmpty(converted))
            {
                ct.ThrowIfCancellationRequested();
                return; // failed (status already set) or cancelled
            }
            glbPath = converted;
        }
        else
        {
            glbPath = job.SourcePath;
        }

        Update(jobId, j =>
        {
            j.Status = "importing";
            j.Progress = null;
        });

        GlbStats stats;
        try
        {
            stats = GlbInspector.Inspect(glbPath);
        }
        catch (Exception ex)
        {
            Fail(jobId, "无法解析 GLB：" + ex.Message);
            return;
        }

        string sha;
        try
        {
            sha = await ComputeSha256Async(glbPath, ct);
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            Fail(jobId, "读取文件失败：" + ex.Message);
            return;
        }
        var size = new FileInfo(glbPath).Length;
        var existing = FindByHash(sha);

        string? replaceId = null;
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return;
            if (existing != null)
            {
                if (e.ReplaceModelId == existing.Id || e.Conflict == "replace")
                {
                    replaceId = existing.Id;
                }
                else
                {
                    e.Job.Status = "duplicate";
                    e.Job.Duplicate = new DuplicateInfo { ModelId = existing.Id, ModelName = existing.Name };
                    e.Job.UpdatedAt = DateTimeOffset.Now;
                    _log?.Invoke("duplicate " + job.FileName + " == " + existing.Name + " (" + existing.Id + ")");
                    return;
                }
            }
        }

        if (replaceId != null)
        {
            await ReplaceExistingAsync(jobId, replaceId, glbPath, size, sha, stats, ct);
            return;
        }

        // New model folder.
        var id = NewModelId();
        var dir = _library.GetModelDir(id);
        var created = false;
        try
        {
            Directory.CreateDirectory(dir);
            created = true;
            await CopyAtomicAsync(glbPath, Path.Combine(dir, "model.glb"), ct);
            var name = ModelNameFromFile(job.FileName);
            if (string.IsNullOrWhiteSpace(name)) name = id;
            name = name.Trim();
            if (name.Length > 120) name = name[..120];
            var rec = new ModelRecord
            {
                Version = 1,
                Id = id,
                Name = name,
                SourceType = sourceType,
                SourceFile = job.FileName,
                ImportedAt = DateTimeOffset.Now,
                Glb = new GlbInfo
                {
                    File = "model.glb",
                    Bytes = size,
                    Sha256 = sha,
                    Vertices = stats.Vertices,
                    Triangles = stats.Triangles,
                    Meshes = stats.Meshes,
                    Materials = stats.Materials,
                },
                Thumbnail = null,
            };
            _library.WriteRecord(rec);
            _log?.Invoke("import ok " + jobId + " -> " + id + " " + name + " tris=" + stats.Triangles +
                         (isP2c ? " (p2c)" : ""));
            if (isP2c)
            {
                try { _motionStore.SyncModelMotions(id, name); }
                catch (Exception mex) { _log?.Invoke("motion sync failed " + id + ": " + mex.Message); }
            }
            SetThumbPhase(jobId, id, name);
        }
        catch (OperationCanceledException)
        {
            if (created) TryDeleteDir(dir);
            throw;
        }
        catch (Exception ex)
        {
            if (created) TryDeleteDir(dir);
            Fail(jobId, "写入模型库失败：" + ex.Message);
        }
    }

    /// <summary>Runs the Python converter once per job; the output goes under data\tmp\job-&lt;id&gt;.</summary>
    private async Task<string?> EnsureConvertedAsync(string jobId, ImportJob job, CancellationToken ct)
    {
        lock (_gate)
        {
            if (_byId.TryGetValue(jobId, out var e) && !string.IsNullOrEmpty(e.GlbPath) && File.Exists(e.GlbPath))
                return e.GlbPath;
        }

        var settings = AppSettingsStore.Current;
        var python = PythonLocator.Find(settings.PythonPath);
        if (python == null)
        {
            Fail(jobId, "未找到可用的 Python 3：请在「设置」里填写 python.exe 路径");
            return null;
        }
        var script = Path.Combine(AppContext.BaseDirectory, "scripts", "p2c_to_obj.py");
        if (!File.Exists(script))
        {
            Fail(jobId, "找不到转换脚本：scripts\\p2c_to_obj.py");
            return null;
        }
        var tempRoot = Path.Combine(_dataRoot, "tmp", "job-" + jobId);
        Directory.CreateDirectory(tempRoot);
        lock (_gate)
        {
            if (_byId.TryGetValue(jobId, out var e)) e.TempDir = tempRoot;
        }
        var logFile = Path.Combine(_dataRoot, "logs", "convert-" + jobId + ".log");
        Update(jobId, j =>
        {
            j.Status = "converting";
            j.Error = null;
            j.Warning = null;
            j.Progress = new JobProgress { Done = 0, Total = 0, Label = "准备转换" };
            j.UpdatedAt = DateTimeOffset.Now;
        });
        _log?.Invoke("convert start " + jobId + " python=" + python + " src=" + job.SourcePath);

        var res = await ConverterRunner.RunAsync(python, script, job.SourcePath, tempRoot, settings, logFile,
            p => Update(jobId, j =>
            {
                j.Progress = new JobProgress { Done = p.Done, Total = p.Total, Label = p.Label };
                j.UpdatedAt = DateTimeOffset.Now;
            }), ct);

        if (res.Canceled || ct.IsCancellationRequested)
        {
            _log?.Invoke("convert cancelled " + jobId + " in " + res.ElapsedSec.ToString("F1") + "s");
            return null;
        }
        if (!res.Success)
        {
            var err = (res.Error ?? "转换失败").Trim();
            if (err.Length > 400) err = err[..400] + "…";
            Fail(jobId, err);
            _log?.Invoke("convert failed " + jobId + ": " + (res.Error ?? "") + " log=" + logFile);
            return null;
        }

        lock (_gate)
        {
            if (_byId.TryGetValue(jobId, out var e)) e.GlbPath = res.GlbPath;
        }
        _log?.Invoke("convert ok " + jobId + " " + res.GlbPath + " " + res.GlbBytes + "B " +
                     res.ElapsedSec.ToString("F1") + "s");
        return res.GlbPath;
    }

    private async Task ReplaceExistingAsync(string jobId, string modelId, string sourcePath, long size,
        string sha, GlbStats stats, CancellationToken ct)
    {
        var rec = _library.ReadRecord(modelId);
        if (rec == null)
        {
            Fail(jobId, "要替换的模型记录不存在");
            return;
        }
        try
        {
            var target = _library.GetGlbPath(modelId);
            await CopyAtomicAsync(sourcePath, target, ct);
            rec.Glb = new GlbInfo
            {
                File = "model.glb",
                Bytes = size,
                Sha256 = sha,
                Vertices = stats.Vertices,
                Triangles = stats.Triangles,
                Meshes = stats.Meshes,
                Materials = stats.Materials,
            };
            rec.Thumbnail = null;
            _library.WriteRecord(rec);
            _log?.Invoke("replace ok " + jobId + " -> " + modelId + " " + rec.Name);
            if (string.Equals(rec.SourceType, "p2c", StringComparison.OrdinalIgnoreCase))
            {
                try { _motionStore.SyncModelMotions(modelId, rec.Name); }
                catch (Exception mex) { _log?.Invoke("motion sync failed " + modelId + ": " + mex.Message); }
            }
            SetThumbPhase(jobId, modelId, rec.Name, replace: true);
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            Fail(jobId, "替换模型文件失败：" + ex.Message);
        }
    }

    private async Task ProcessMotionImportAsync(string jobId, ImportJob job, CancellationToken ct)
    {
        ct.ThrowIfCancellationRequested();
        Update(jobId, j =>
        {
            j.Kind = "motion";
            j.Status = "importing";
            j.Progress = new JobProgress { Label = "解析动作" };
            j.Error = null;
            j.Warning = null;
        });
        try
        {
            var res = await Task.Run(() => _motionStore.ImportP2cm(job.SourcePath), ct);
            lock (_gate)
            {
                if (!_byId.TryGetValue(jobId, out var e)) return;
                if (e.Job.Status == "cancelled") return;
                var now = DateTimeOffset.Now;
                e.Job.Kind = "motion";
                e.Job.MotionId = res.Motion.Id;
                e.Job.MotionName = res.Motion.Name;
                e.Job.Status = "ready";
                e.Job.Warning = res.Duplicate ? "动作库中已存在相同动作，未重复导入" : null;
                e.Job.Error = null;
                e.Job.Progress = null;
                e.Job.UpdatedAt = now;
                e.Job.FinishedAt = now;
            }
            _log?.Invoke("motion import ok " + jobId + " -> " + res.Motion.Id + " " + res.Motion.Name +
                         " frames=" + res.Motion.Frames + (res.Duplicate ? " (duplicate)" : ""));
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            Fail(jobId, "导入动作失败：" + ex.Message);
        }
    }

    private void SetThumbPhase(string jobId, string modelId, string modelName, bool replace = false)
    {
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return;
            e.Job.ModelId = modelId;
            e.Job.ModelName = modelName;
            e.Job.Status = "thumbnail";
            e.Job.Progress = null;
            e.Job.Error = null;
            e.Job.Warning = replace ? "正在替换已有模型并重新生成缩略图" : null;
            e.Job.UpdatedAt = DateTimeOffset.Now;
            _thumbQueue.Writer.TryWrite(jobId);
        }
    }

    private async Task ProcessThumbAsync(string jobId, string modelId, string kind, CancellationToken ct)
    {
        if (!LibraryStore.IsValidId(modelId) || !Directory.Exists(_library.GetModelDir(modelId)) ||
            !File.Exists(_library.GetGlbPath(modelId)))
        {
            ThumbFail(jobId, "缩略图生成失败：模型文件不存在");
            return;
        }
        ct.ThrowIfCancellationRequested();

        var url = _baseUrl().TrimEnd('/') + "/view/" + modelId + "?thumb=1&t=" + _token;
        var outPng = _library.GetThumbPath(modelId);
        var work = Path.Combine(_dataRoot, "tmp", "thumb-" + Guid.NewGuid().ToString("N")[..8]);
        ThumbnailCaptureResult? res = null;
        try
        {
            Directory.CreateDirectory(work);
            for (var attempt = 1; attempt <= 2; attempt++)
            {
                ct.ThrowIfCancellationRequested();
                res = await ThumbnailService.CaptureAsync(url, outPng, work, 720, 900, 60000, ct);
                if (res.Ok) break;
                _log?.Invoke("thumbnail attempt " + attempt + " failed for " + modelId + ": " + res.Error);
                if (attempt < 2) await Task.Delay(400, ct);
            }
        }
        finally
        {
            try { if (Directory.Exists(work)) Directory.Delete(work, recursive: true); } catch { /* ignore */ }
        }

        if (res != null && res.Ok)
        {
            var rec = _library.ReadRecord(modelId);
            if (rec != null)
            {
                rec.Thumbnail = new ThumbInfo
                {
                    File = "thumbnail.png",
                    Width = res.Width,
                    Height = res.Height,
                    GeneratedAt = DateTimeOffset.Now,
                };
                _library.WriteRecord(rec);
            }
            lock (_gate)
            {
                if (_byId.TryGetValue(jobId, out var e))
                {
                    e.Job.Status = "ready";
                    e.Job.Error = null;
                    e.Job.Warning = null;
                    e.Job.Progress = null;
                    e.Job.UpdatedAt = DateTimeOffset.Now;
                    e.Job.FinishedAt = DateTimeOffset.Now;
                }
            }
            _log?.Invoke("thumbnail ok " + modelId + " " + res.Width + "x" + res.Height + " " + res.Bytes + "B " + res.ElapsedMs + "ms");
        }
        else
        {
            var err = res?.Error ?? "未知错误";
            ThumbFail(jobId, "缩略图生成失败：" + err);
            _log?.Invoke("thumbnail failed " + modelId + ": " + err);
        }
    }

    private void ThumbFail(string jobId, string message)
    {
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return;
            var now = DateTimeOffset.Now;
            if (e.Job.Kind == "thumbnail")
            {
                e.Job.Status = "failed";
                e.Job.Error = message;
                e.Job.FinishedAt = now;
            }
            else
            {
                e.Job.Status = "ready";
                e.Job.Warning = message;
                e.Job.Error = null;
                e.Job.FinishedAt = now;
            }
            e.Job.Progress = null;
            e.Job.UpdatedAt = now;
        }
    }

    // ------------------------------------------------------------ helpers --

    private CancellationTokenSource NewJobCts() => CancellationTokenSource.CreateLinkedTokenSource(_cts.Token);

    private CancellationToken GetJobToken(string jobId, CancellationToken fallback)
    {
        lock (_gate)
        {
            return _byId.TryGetValue(jobId, out var e) && e.Cts != null ? e.Cts.Token : fallback;
        }
    }

    private void FinishCancelled(string jobId)
    {
        lock (_gate)
        {
            if (_byId.TryGetValue(jobId, out var e)) FinishCancelledLocked(e);
        }
    }

    private static void FinishCancelledLocked(JobEntry e)
    {
        if (e.Job.Status is "ready" or "failed" or "cancelled") return;
        var now = DateTimeOffset.Now;
        e.Job.Status = "cancelled";
        e.Job.Error = "已取消";
        e.Job.Warning = null;
        e.Job.Progress = null;
        e.Job.Duplicate = null;
        e.Job.UpdatedAt = now;
        e.Job.FinishedAt = now;
    }

    /// <summary>Removes the job's temp conversion folder once the job is in a terminal state.</summary>
    private void CleanupTempIfDone(string jobId)
    {
        string? temp = null;
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return;
            if (IsActiveStatus(e.Job.Status) || e.Job.Status == "duplicate") return;
            temp = e.TempDir;
            e.TempDir = null;
            e.GlbPath = null;
        }
        if (!string.IsNullOrEmpty(temp)) TryDeleteDir(temp);
    }

    private void CleanupStaleTemp()
    {
        try
        {
            var tmp = Path.Combine(_dataRoot, "tmp");
            if (!Directory.Exists(tmp)) return;
            var cutoff = DateTime.UtcNow.AddHours(-24);
            foreach (var dir in Directory.GetDirectories(tmp))
            {
                var name = Path.GetFileName(dir);
                if (!name.StartsWith("job-", StringComparison.Ordinal) && !name.StartsWith("thumb-", StringComparison.Ordinal))
                    continue;
                try
                {
                    if (Directory.GetLastWriteTimeUtc(dir) < cutoff) Directory.Delete(dir, recursive: true);
                }
                catch { /* best effort */ }
            }
        }
        catch { /* best effort */ }
    }

    private static string ModelNameFromFile(string fileName)
    {
        var name = fileName ?? "";
        if (name.EndsWith(".assetbundle", StringComparison.OrdinalIgnoreCase))
            return name[..^".assetbundle".Length];
        return Path.GetFileNameWithoutExtension(name);
    }

    private static async Task<string> ComputeSha256Async(string path, CancellationToken ct)
    {
        await using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read,
            1024 * 1024, FileOptions.Asynchronous | FileOptions.SequentialScan);
        using var sha = SHA256.Create();
        var hash = await sha.ComputeHashAsync(fs, ct);
        return Convert.ToHexString(hash).ToLowerInvariant();
    }

    private static async Task CopyAtomicAsync(string src, string dst, CancellationToken ct)
    {
        var dir = Path.GetDirectoryName(dst)!;
        Directory.CreateDirectory(dir);
        var tmp = dst + ".new";
        try
        {
            await using (var input = new FileStream(src, FileMode.Open, FileAccess.Read, FileShare.Read,
                             1024 * 1024, FileOptions.Asynchronous | FileOptions.SequentialScan))
            await using (var output = new FileStream(tmp, FileMode.Create, FileAccess.Write, FileShare.None,
                             1024 * 1024, FileOptions.Asynchronous))
            {
                await input.CopyToAsync(output, ct);
                await output.FlushAsync(ct);
            }
            File.Move(tmp, dst, overwrite: true);
        }
        catch
        {
            try { if (File.Exists(tmp)) File.Delete(tmp); } catch { /* ignore */ }
            throw;
        }
    }

    private ModelSummary? FindByHash(string sha)
    {
        if (string.IsNullOrEmpty(sha)) return null;
        foreach (var m in _library.ListAll())
        {
            if (m.Glb != null && string.Equals(m.Glb.Sha256, sha, StringComparison.OrdinalIgnoreCase))
                return m;
        }
        return null;
    }

    private void TryDeleteDir(string dir)
    {
        for (var attempt = 0; attempt < 2; attempt++)
        {
            try
            {
                if (Directory.Exists(dir)) Directory.Delete(dir, recursive: true);
                if (!Directory.Exists(dir)) return;
            }
            catch
            {
                if (attempt == 0) Thread.Sleep(150);
            }
        }
    }

    private string NewJobIdLocked()
    {
        for (var i = 0; i < 20; i++)
        {
            var id = Convert.ToHexString(RandomNumberGenerator.GetBytes(4)).ToLowerInvariant();
            if (!_byId.ContainsKey(id)) return id;
        }
        return Guid.NewGuid().ToString("N")[..8];
    }

    private string NewModelId()
    {
        for (var i = 0; i < 30; i++)
        {
            var id = DateTime.Now.ToString("yyyyMMdd-HHmmss") + "-" +
                     Convert.ToHexString(RandomNumberGenerator.GetBytes(2)).ToLowerInvariant();
            if (!Directory.Exists(_library.GetModelDir(id))) return id;
            Thread.Sleep(15);
        }
        return DateTime.Now.ToString("yyyyMMdd-HHmmss") + "-" + Guid.NewGuid().ToString("N")[..4];
    }

    private void TrimJobsLocked()
    {
        while (_entries.Count > 80)
        {
            var idx = _entries.FindIndex(e => e.Job.Status is "ready" or "failed" or "cancelled");
            if (idx < 0) break;
            _byId.Remove(_entries[idx].Job.Id);
            _entries.RemoveAt(idx);
        }
    }

    private static void MarkFailed(ImportJob job, string message)
    {
        var now = DateTimeOffset.Now;
        job.Status = "failed";
        job.Error = message;
        job.FinishedAt = now;
        job.UpdatedAt = now;
    }

    private void Fail(string jobId, string message)
    {
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return;
            MarkFailed(e.Job, message);
            e.Job.Progress = null;
        }
        _log?.Invoke("job " + jobId + " failed: " + message);
    }

    private void Update(string jobId, Action<ImportJob> mutate)
    {
        lock (_gate)
        {
            if (!_byId.TryGetValue(jobId, out var e)) return;
            mutate(e.Job);
            e.Job.UpdatedAt = DateTimeOffset.Now;
        }
    }

    private ImportJob? Snapshot(string jobId)
    {
        lock (_gate)
        {
            return _byId.TryGetValue(jobId, out var e) ? Clone(e.Job) : null;
        }
    }

    private static ImportJob Clone(ImportJob j) => new()
    {
        Id = j.Id,
        Kind = j.Kind,
        SourcePath = j.SourcePath,
        FileName = j.FileName,
        Size = j.Size,
        Status = j.Status,
        ModelId = j.ModelId,
        ModelName = j.ModelName,
        MotionId = j.MotionId,
        MotionName = j.MotionName,
        Duplicate = j.Duplicate == null ? null : new DuplicateInfo
        {
            ModelId = j.Duplicate.ModelId,
            ModelName = j.Duplicate.ModelName,
        },
        Error = j.Error,
        Warning = j.Warning,
        Progress = j.Progress == null ? null : new JobProgress
        {
            Done = j.Progress.Done,
            Total = j.Progress.Total,
            Label = j.Progress.Label,
        },
        CreatedAt = j.CreatedAt,
        UpdatedAt = j.UpdatedAt,
        FinishedAt = j.FinishedAt,
    };

    public async ValueTask DisposeAsync()
    {
        try { _cts.Cancel(); } catch { /* ignore */ }
        _importQueue.Writer.TryComplete();
        _thumbQueue.Writer.TryComplete();
        try
        {
            await Task.WhenAll(_importWorker, _thumbWorker).WaitAsync(TimeSpan.FromSeconds(8));
        }
        catch
        {
            // Workers stop when their cancellation token fires; the process is exiting anyway.
        }
        _cts.Dispose();
    }
}
