using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using ModelBrowser.Services;

namespace ModelBrowser;

/// <summary>
/// Loopback-only HTTP server for the model library. Serves the web UI and a
/// small JSON API. Every API call must carry the per-session token that is
/// injected into the HTML pages by this server.
/// </summary>
public sealed class LocalServer : IAsyncDisposable
{
    private readonly HttpListener _listener;
    private readonly CancellationTokenSource _cts = new();
    private readonly string _webRoot;
    private readonly string _dataRoot;
    private readonly string _appVersion;
    private readonly HashSet<string> _allowedHosts;
    private readonly LibraryStore _library;
    private readonly LightingStore _lighting;
    private readonly BackgroundStore _background;
    private readonly ViewerStateStore _viewerState;
    private readonly MaterialStore _materials;
    private readonly MotionStore _motions;
    private readonly ImportService _import;
    private readonly object _logLock = new();

    public int Port { get; }
    public string Token { get; }
    public string BaseUrl => "http://127.0.0.1:" + Port + "/";
    public string WebRoot => _webRoot;
    public string DataRoot => _dataRoot;

    private LocalServer(HttpListener listener, int port, string webRoot, string dataRoot, string appVersion)
    {
        _listener = listener;
        Port = port;
        _webRoot = Path.GetFullPath(webRoot);
        _dataRoot = Path.GetFullPath(dataRoot);
        _appVersion = appVersion;
        Token = Convert.ToHexString(RandomNumberGenerator.GetBytes(16)).ToLowerInvariant();
        _allowedHosts = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "127.0.0.1:" + port,
            "localhost:" + port,
        };
        _library = new LibraryStore(_dataRoot, msg => ServerLog("LIB " + msg));
        _lighting = new LightingStore(_dataRoot, msg => ServerLog("LIGHT " + msg));
        _background = new BackgroundStore(_dataRoot, msg => ServerLog("BG " + msg));
        _viewerState = new ViewerStateStore(_dataRoot, msg => ServerLog("VIEWER " + msg));
        _materials = new MaterialStore(_dataRoot, msg => ServerLog("MAT " + msg));
        _motions = new MotionStore(_dataRoot, _library, msg => ServerLog("MOTION " + msg));
        try { _motions.MigrateLegacyModels(); }
        catch (Exception ex) { ServerLog("MOTION migrate failed: " + ex.Message); }
        _import = new ImportService(_dataRoot, _library, _motions, () => BaseUrl, Token, msg => ServerLog("IMPORT " + msg));
    }

    public static LocalServer Start(string webRoot, string dataRoot, string appVersion)
    {
        Exception? last = null;
        for (var attempt = 0; attempt < 8; attempt++)
        {
            var port = GetFreePort();
            var listener = new HttpListener();
            listener.Prefixes.Add("http://127.0.0.1:" + port + "/");
            try
            {
                listener.Start();
                var server = new LocalServer(listener, port, webRoot, dataRoot, appVersion);
                _ = server.RunAsync();
                return server;
            }
            catch (Exception ex)
            {
                last = ex;
                try { listener.Close(); } catch { }
            }
        }
        throw new InvalidOperationException("无法启动本地服务：" + (last?.Message ?? "端口不可用"), last);
    }

    private static int GetFreePort()
    {
        var tcp = new TcpListener(IPAddress.Loopback, 0);
        tcp.Start();
        var port = ((IPEndPoint)tcp.LocalEndpoint).Port;
        tcp.Stop();
        return port;
    }

    private async Task RunAsync()
    {
        while (!_cts.IsCancellationRequested && _listener.IsListening)
        {
            HttpListenerContext context;
            try
            {
                context = await _listener.GetContextAsync();
            }
            catch
            {
                break;
            }
            _ = Task.Run(() => HandleAsync(context));
        }
    }

    private async Task HandleAsync(HttpListenerContext ctx)
    {
        var req = ctx.Request;
        var res = ctx.Response;
        try
        {
            var path = req.Url?.AbsolutePath ?? "/";
            if (!_allowedHosts.Contains(req.Url?.Authority ?? string.Empty))
            {
                await WriteJsonAsync(res, 403, new { error = "仅允许本机访问" });
                return;
            }

            if (path.StartsWith("/api/", StringComparison.Ordinal))
            {
                await HandleApiAsync(ctx, path);
                return;
            }

            if (path.StartsWith("/view/", StringComparison.Ordinal))
            {
                await ServeViewerAsync(ctx, path);
                return;
            }

            await ServeStaticAsync(ctx, path);
        }
        catch (Exception ex)
        {
            ServerLog("ERR " + ex);
            try
            {
                await WriteJsonAsync(res, 500, new { error = "内部错误", detail = ex.Message });
            }
            catch
            {
                // Response already started or client gone.
            }
        }
    }

    private void ServerLog(string msg)
    {
        try
        {
            var dir = Path.Combine(_dataRoot, "logs");
            Directory.CreateDirectory(dir);
            lock (_logLock)
                File.AppendAllText(Path.Combine(dir, "server.log"),
                    DateTime.Now.ToString("HH:mm:ss.fff") + " " + msg + Environment.NewLine, Encoding.UTF8);
        }
        catch
        {
            // Logging must never break serving.
        }
    }

    // ------------------------------------------------------------------ API --

    private async Task HandleApiAsync(HttpListenerContext ctx, string path)
    {
        var req = ctx.Request;
        var res = ctx.Response;

        if (!IsAuthorized(req))
        {
            await WriteJsonAsync(res, 401, new { error = "缺少或无效的会话令牌" });
            return;
        }

        try
        {
            var method = req.HttpMethod.ToUpperInvariant();
            var seg = path.Split('/', StringSplitOptions.RemoveEmptyEntries);

            // /api/health
            if (seg.Length == 2 && seg[1] == "health")
            {
                if (method != "GET") { await MethodNotAllowedAsync(res); return; }
                var jobs = _import.GetJobs();
                var all = _library.ListAll();
                await WriteJsonAsync(res, 200, new
                {
                    ok = true,
                    app = "ModelBrowser",
                    version = _appVersion,
                    stage = "M3",
                    dataRoot = _dataRoot,
                    port = Port,
                    modelCount = all.Count,
                    activeJobs = jobs.Active,
                });
                return;
            }

            // /api/settings
            if (seg.Length == 2 && seg[1] == "settings")
            {
                if (method == "GET")
                {
                    await WriteJsonAsync(res, 200, BuildSettingsResponse());
                    return;
                }
                if (method == "POST")
                {
                    var body = await ReadBodyAsync(req);
                    AppSettings candidate;
                    try
                    {
                        candidate = AppSettingsStore.Current.Clone();
                        MergeSettingsJson(body, candidate);
                    }
                    catch (JsonException)
                    {
                        await WriteJsonAsync(res, 400, new { error = "请求 JSON 格式错误" });
                        return;
                    }
                    AppSettingsStore.Save(candidate);
                    ServerLog("settings updated python=" + candidate.PythonPath + " browser=" + candidate.BrowserPath +
                              " hairDensity=" + candidate.HairDensity + " hairPoints=" + candidate.HairPoints +
                              " hairWidth=" + candidate.HairWidth + " maxTex=" + candidate.MaxTexSize + " smooth=" + candidate.SmoothEdges + " mirror=" + candidate.MirrorX + " flip=" + candidate.TexFlip +
                              " idle=" + candidate.ConvertIdleTimeoutSec + " max=" + candidate.ConvertMaxTimeoutSec +
                              " bg=" + candidate.ViewerBackground +
                              " dataDir=" + candidate.DataDir);
                    await WriteJsonAsync(res, 200, BuildSettingsResponse());
                    return;
                }
                await MethodNotAllowedAsync(res);
                return;
            }

            // /api/import/...
            if (seg.Length >= 2 && seg[1] == "import")
            {
                if (seg.Length == 3 && seg[2] == "paths" && method == "POST")
                {
                    await HandleImportPathsAsync(req, res);
                    return;
                }
                if (seg.Length == 3 && seg[2] == "jobs" && method == "GET")
                {
                    await WriteJsonAsync(res, 200, _import.GetJobs());
                    return;
                }
                if (seg.Length == 5 && seg[2] == "jobs" && (seg[4] == "cancel" || seg[4] == "retry") && method == "POST")
                {
                    var jobId = seg[3];
                    if (string.IsNullOrEmpty(jobId) || !System.Text.RegularExpressions.Regex.IsMatch(jobId, "^[0-9a-f]{8}$"))
                    {
                        await WriteJsonAsync(res, 404, new { error = "任务不存在" });
                        return;
                    }
                    var job = seg[4] == "cancel" ? _import.CancelJob(jobId) : _import.RetryJob(jobId);
                    if (job == null) { await WriteJsonAsync(res, 404, new { error = "任务不存在" }); return; }
                    await WriteJsonAsync(res, 200, job);
                    return;
                }
                if (seg.Length == 5 && seg[2] == "jobs" && seg[4] == "resolve" && method == "POST")
                {
                    var jobId = seg[3];
                    if (string.IsNullOrEmpty(jobId) || !System.Text.RegularExpressions.Regex.IsMatch(jobId, "^[0-9a-f]{8}$"))
                    {
                        await WriteJsonAsync(res, 404, new { error = "任务不存在" });
                        return;
                    }
                    var body = await ReadBodyAsync(req);
                    string? action = null;
                    try
                    {
                        using var doc = JsonDocument.Parse(body);
                        if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                            doc.RootElement.TryGetProperty("action", out var actEl) &&
                            actEl.ValueKind == JsonValueKind.String)
                            action = actEl.GetString();
                    }
                    catch (JsonException)
                    {
                        await WriteJsonAsync(res, 400, new { error = "请求 JSON 格式错误" });
                        return;
                    }
                    var resolved = _import.ResolveJob(jobId, action);
                    if (resolved == null) { await WriteJsonAsync(res, 404, new { error = "任务不存在" }); return; }
                    await WriteJsonAsync(res, 200, resolved);
                    return;
                }
                await WriteJsonAsync(res, 404, new { error = "接口不存在", path });
                return;
            }

            // /api/models
            if (seg.Length == 2 && seg[1] == "models")
            {
                if (method != "GET") { await MethodNotAllowedAsync(res); return; }
                var st = HandleListModels(req);
                await WriteJsonAsync(res, 200, st);
                return;
            }

            // /api/config/lighting
            if (seg.Length >= 3 && seg[1] == "config" && seg[2] == "lighting")
            {
                if (method == "GET")
                {
                    await WriteJsonAsync(res, 200, _lighting.GetGlobal());
                    return;
                }
                if (method == "PUT")
                {
                    var body = await ReadBodyAsync(req);
                    await WriteJsonAsync(res, 200, _lighting.SaveGlobal(body));
                    return;
                }
                await MethodNotAllowedAsync(res);
                return;
            }

            // /api/motions — independent motion library (decoupled from models)
            if (seg.Length >= 2 && seg[1] == "motions")
            {
                if (seg.Length == 2)
                {
                    if (method != "GET") { await MethodNotAllowedAsync(res); return; }
                    await WriteJsonAsync(res, 200, new { motions = _motions.ListAll() });
                    return;
                }
                var motionId = Uri.UnescapeDataString(seg[2]);
                if (!MotionStore.IsValidId(motionId))
                {
                    await WriteJsonAsync(res, 400, new { error = "动作 id 无效" });
                    return;
                }
                if (seg.Length == 3 && method == "DELETE")
                {
                    var rec = _motions.Get(motionId);
                    if (rec == null) { await WriteJsonAsync(res, 404, new { error = "动作不存在" }); return; }
                    if (!_motions.Delete(motionId, out var delErr))
                    {
                        await WriteJsonAsync(res, 500, new { error = delErr });
                        return;
                    }
                    ServerLog("motion deleted to recycle bin " + motionId + " " + rec.Name);
                    await WriteJsonAsync(res, 200, new { ok = true, id = motionId });
                    return;
                }
                if (seg.Length == 4 && seg[3] == "bgm")
                {
                    if (method == "GET" || method == "HEAD")
                    {
                        var bgm = _motions.GetBgm(motionId);
                        if (bgm == null)
                        {
                            await WriteJsonAsync(res, 404, new { error = "该动作未绑定背景音乐" });
                            return;
                        }
                        await ServeFileRangeAsync(ctx, bgm.Value.Path, bgm.Value.Mime);
                        return;
                    }
                    if (method == "POST")
                    {
                        if (_motions.Get(motionId) == null)
                        {
                            await WriteJsonAsync(res, 404, new { error = "动作不存在" });
                            return;
                        }
                        if (req.ContentLength64 > MotionStore.MaxBgmBytes)
                        {
                            await WriteJsonAsync(res, 400, new { error = "音乐文件过大（上限 200 MB）" });
                            return;
                        }
                        var fileName = req.QueryString["name"] ?? "音乐";
                        MotionRecord? updated;
                        try
                        {
                            updated = _motions.SetBgm(motionId, fileName, req.InputStream, req.ContentLength64);
                        }
                        catch (ArgumentException ex)
                        {
                            await WriteJsonAsync(res, 400, new { error = ex.Message });
                            return;
                        }
                        if (updated == null)
                        {
                            await WriteJsonAsync(res, 404, new { error = "动作不存在" });
                            return;
                        }
                        ServerLog("motion bgm bound " + motionId + " " + updated.BgmName + " bytes=" + updated.BgmBytes);
                        await WriteJsonAsync(res, 200, updated);
                        return;
                    }
                    if (method == "DELETE")
                    {
                        var cleared = _motions.ClearBgm(motionId);
                        if (cleared == null)
                        {
                            await WriteJsonAsync(res, 404, new { error = "动作不存在" });
                            return;
                        }
                        ServerLog("motion bgm cleared " + motionId);
                        await WriteJsonAsync(res, 200, cleared);
                        return;
                    }
                    await MethodNotAllowedAsync(res);
                    return;
                }
                if (seg.Length == 4 && seg[3] == "data" && method == "GET")
                {
                    if (_motions.Get(motionId) == null)
                    {
                        await WriteJsonAsync(res, 404, new { error = "动作不存在" });
                        return;
                    }
                    try
                    {
                        await WriteJsonAsync(res, 200, _motions.GetPayload(motionId));
                    }
                    catch (KeyNotFoundException)
                    {
                        await WriteJsonAsync(res, 404, new { error = "动作不存在" });
                    }
                    catch (InvalidDataException ex)
                    {
                        await WriteJsonAsync(res, 400, new { error = "读取动作失败：" + ex.Message });
                    }
                    return;
                }
                if (seg.Length == 4 && seg[3] == "rename" && method == "POST")
                {
                    if (_motions.Get(motionId) == null)
                    {
                        await WriteJsonAsync(res, 404, new { error = "动作不存在" });
                        return;
                    }
                    var body = await ReadBodyAsync(req);
                    string? name = null;
                    try
                    {
                        using var doc = JsonDocument.Parse(body);
                        if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                            doc.RootElement.TryGetProperty("name", out var ne) &&
                            ne.ValueKind == JsonValueKind.String)
                            name = ne.GetString();
                    }
                    catch (JsonException) { throw new ArgumentException("请求 JSON 格式错误"); }
                    if (name == null)
                    {
                        await WriteJsonAsync(res, 400, new { error = "缺少 name" });
                        return;
                    }
                    var updated = _motions.Rename(motionId, name);
                    if (updated == null)
                    {
                        await WriteJsonAsync(res, 404, new { error = "动作不存在" });
                        return;
                    }
                    await WriteJsonAsync(res, 200, updated);
                    return;
                }
                await WriteJsonAsync(res, 404, new { error = "接口不存在", path });
                return;
            }

            // /api/models/<id>/...
            if (seg.Length >= 3 && seg[1] == "models")
            {
                var id = Uri.UnescapeDataString(seg[2]);
                if (!LibraryStore.IsValidId(id))
                {
                    await WriteJsonAsync(res, 400, new { error = "模型 id 无效" });
                    return;
                }

                if (seg.Length == 3 && method == "GET")
                {
                    var summary = _library.GetSummary(id);
                    if (summary == null) { await NotFoundModelAsync(res); return; }
                    await WriteJsonAsync(res, 200, summary);
                    return;
                }

                if (seg.Length == 3 && method == "DELETE")
                {
                    var summary = _library.GetSummary(id);
                    if (summary == null) { await NotFoundModelAsync(res); return; }
                    if (_import.HasActiveForModel(id))
                    {
                        await WriteJsonAsync(res, 409, new { error = "该模型正在导入或生成缩略图，请稍后再删除" });
                        return;
                    }
                    var dir = _library.GetModelDir(id);
                    if (!RecycleBin.TryMoveToRecycleBin(dir, out var recycleError))
                    {
                        await WriteJsonAsync(res, 500, new { error = recycleError });
                        return;
                    }
                    if (Directory.Exists(dir))
                    {
                        await WriteJsonAsync(res, 500, new { error = "送入回收站后目录仍存在，请检查文件占用或权限" });
                        return;
                    }
                    ServerLog("model deleted to recycle bin " + id + " " + summary.Name);
                    await WriteJsonAsync(res, 200, new { ok = true, id });
                    return;
                }

                if (seg.Length == 4 && seg[3] == "lighting")
                {
                    if (method == "GET")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _lighting.Resolve(id));
                        return;
                    }
                    if (method == "PUT")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        var body = await ReadBodyAsync(req);
                        await WriteJsonAsync(res, 200, _lighting.SaveModel(id, body));
                        return;
                    }
                    if (method == "DELETE")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _lighting.ClearModel(id));
                        return;
                    }
                    await MethodNotAllowedAsync(res);
                    return;
                }

                if (seg.Length == 4 && seg[3] == "background")
                {
                    if (method == "GET")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _background.Resolve(id));
                        return;
                    }
                    if (method == "PUT")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        var body = await ReadBodyAsync(req);
                        await WriteJsonAsync(res, 200, _background.SaveModel(id, body));
                        return;
                    }
                    if (method == "DELETE")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _background.ClearModel(id));
                        return;
                    }
                    await MethodNotAllowedAsync(res);
                    return;
                }

                if (seg.Length == 4 && seg[3] == "viewer-state")
                {
                    if (method == "GET")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _viewerState.Get(id));
                        return;
                    }
                    if (method == "PUT")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        var body = await ReadBodyAsync(req);
                        await WriteJsonAsync(res, 200, _viewerState.Save(id, body));
                        return;
                    }
                    if (method == "DELETE")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _viewerState.Clear(id));
                        return;
                    }
                    await MethodNotAllowedAsync(res);
                    return;
                }

                if (seg.Length == 4 && seg[3] == "materials")
                {
                    if (method == "GET")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _materials.Get(id));
                        return;
                    }
                    if (method == "PUT")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        var body = await ReadBodyAsync(req);
                        await WriteJsonAsync(res, 200, _materials.Save(id, body));
                        return;
                    }
                    if (method == "DELETE")
                    {
                        if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                        await WriteJsonAsync(res, 200, _materials.Clear(id));
                        return;
                    }
                    await MethodNotAllowedAsync(res);
                    return;
                }

                if (seg.Length == 5 && seg[3] == "materials" && seg[4] == "paste" && method == "POST")
                {
                    if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                    var body = await ReadBodyAsync(req, 256 * 1024);
                    List<string> targetNames;
                    try
                    {
                        targetNames = GlbInspector.ReadMaterialNames(_library.GetGlbPath(id));
                    }
                    catch (InvalidDataException ex)
                    {
                        await WriteJsonAsync(res, 400, new { error = "读取模型材质列表失败：" + ex.Message });
                        return;
                    }
                    var targetSet = new HashSet<string>(targetNames, StringComparer.Ordinal);
                    var result = _materials.Paste(id, body, targetSet);
                    var stateResult = _viewerState.PasteStates(id, body, targetSet);
                    string? sourceId = null;
                    try
                    {
                        using var doc = JsonDocument.Parse(body);
                        if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                            doc.RootElement.TryGetProperty("sourceId", out var sidEl) &&
                            sidEl.ValueKind == JsonValueKind.String)
                        {
                            sourceId = (sidEl.GetString() ?? "").Trim();
                        }
                    }
                    catch (JsonException) { /* validated by the stores above */ }
                    List<string>? sourceNames = null;
                    if (sourceId != null && sourceId.Length > 0 && sourceId != id && _library.GetSummary(sourceId) != null)
                    {
                        try { sourceNames = GlbInspector.ReadMaterialNames(_library.GetGlbPath(sourceId)); }
                        catch (InvalidDataException) { sourceNames = null; }
                    }
                    var hairResult = _viewerState.PasteHair(id, body, sourceNames, targetNames);
                    await WriteJsonAsync(res, 200, new
                    {
                        applied = result.Applied,
                        matched = result.Matched,
                        unmatched = result.Unmatched,
                        config = result.Config,
                        statesApplied = stateResult.Applied,
                        states = stateResult.States,
                        statesSkipped = stateResult.Skipped,
                        statesMissing = stateResult.Missing,
                        hairApplied = hairResult.Applied,
                        hairSkipped = hairResult.SkippedNoHair,
                        hairCurvesApplied = hairResult.CurvesApplied,
                        hairCurveMaterials = hairResult.CurveMaterials,
                        hairCurvesUnmatched = hairResult.CurvesUnmatched,
                    });
                    return;
                }

                if (seg.Length == 4 && seg[3] == "thumb" && method == "GET")
                {
                    if (_library.GetSummary(id) == null) { await NotFoundModelAsync(res); return; }
                    var thumb = _library.GetThumbPath(id);
                    if (!File.Exists(thumb))
                    {
                        await WriteJsonAsync(res, 404, new { error = "尚未生成缩略图" });
                        return;
                    }
                    await ServeFileAsync(res, thumb, "image/png", "no-store");
                    return;
                }

                if (seg.Length == 4 && seg[3] == "thumbnail" && method == "POST")
                {
                    var summary = _library.GetSummary(id);
                    if (summary == null) { await NotFoundModelAsync(res); return; }
                    var job = _import.RegenerateThumbnail(id);
                    if (job == null) { await NotFoundModelAsync(res); return; }
                    await WriteJsonAsync(res, 200, job);
                    return;
                }

                if (seg.Length == 4 && seg[3] == "rename" && method == "POST")
                {
                    var body = await ReadBodyAsync(req);
                    string? name = null;
                    try
                    {
                        using var doc = JsonDocument.Parse(body);
                        if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                            doc.RootElement.TryGetProperty("name", out var nameEl) &&
                            nameEl.ValueKind == JsonValueKind.String)
                        {
                            name = nameEl.GetString();
                        }
                    }
                    catch (JsonException)
                    {
                        await WriteJsonAsync(res, 400, new { error = "请求 JSON 格式错误" });
                        return;
                    }
                    var renamed = _library.Rename(id, name);
                    if (renamed == null) { await NotFoundModelAsync(res); return; }
                    await WriteJsonAsync(res, 200, renamed);
                    return;
                }

                if (seg.Length == 5 && seg[3] == "file" && seg[4] == "model.glb" && method == "GET")
                {
                    var glb = _library.GetGlbPath(id);
                    if (!File.Exists(glb)) { await NotFoundModelAsync(res); return; }
                    await ServeFileAsync(res, glb, "model/gltf-binary", "no-store");
                    return;
                }
            }

            await WriteJsonAsync(res, 404, new { error = "接口不存在", path });
        }
        catch (ArgumentException ex)
        {
            await WriteJsonAsync(res, 400, new { error = ex.Message });
        }
        catch (Exception ex)
        {
            ServerLog("API ERROR " + path + " " + ex);
            await WriteJsonAsync(res, 500, new { error = "内部错误", detail = ex.Message });
        }
    }

    private async Task HandleImportPathsAsync(HttpListenerRequest req, HttpListenerResponse res)
    {
        var body = await ReadBodyAsync(req);
        var paths = new List<string>();
        string? conflict = null;
        try
        {
            using var doc = JsonDocument.Parse(body);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
                throw new ArgumentException("请求 JSON 格式错误");
            if (root.TryGetProperty("paths", out var pe) && pe.ValueKind == JsonValueKind.Array)
            {
                foreach (var el in pe.EnumerateArray())
                {
                    if (el.ValueKind == JsonValueKind.String) paths.Add(el.GetString() ?? "");
                }
            }
            if (root.TryGetProperty("conflict", out var ce) && ce.ValueKind == JsonValueKind.String)
                conflict = ce.GetString();
        }
        catch (JsonException)
        {
            await WriteJsonAsync(res, 400, new { error = "请求 JSON 格式错误" });
            return;
        }
        if (paths.Count == 0)
        {
            await WriteJsonAsync(res, 400, new { error = "paths 不能为空" });
            return;
        }
        if (paths.Count > 200)
        {
            await WriteJsonAsync(res, 400, new { error = "一次最多导入 200 个文件" });
            return;
        }
        var jobs = _import.EnqueuePaths(paths, conflict);
        await WriteJsonAsync(res, 200, new { jobs });
    }

    private object BuildSettingsResponse()
    {
        var s = AppSettingsStore.Current;
        var pythonEffective = PythonLocator.Find(s.PythonPath);
        var browserEffective = BrowserLocator.Find(s.BrowserPath);
        var pythonAuto = string.IsNullOrEmpty(s.PythonPath) ? pythonEffective : PythonLocator.Find("");
        var browserAuto = string.IsNullOrEmpty(s.BrowserPath) ? browserEffective : BrowserLocator.Find("");
        var pendingData = "";
        if (!string.IsNullOrEmpty(s.DataDir))
        {
            try
            {
                var full = Path.GetFullPath(s.DataDir).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                var current = _dataRoot.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                if (!string.Equals(full, current, StringComparison.OrdinalIgnoreCase)) pendingData = full;
            }
            catch { /* invalid path was already rejected when saving */ }
        }
        return new
        {
            ok = true,
            settings = s,
            dataRoot = _dataRoot,
            dataRootPending = pendingData,
            settingsPath = AppSettingsStore.FilePath(),
            detected = new
            {
                python = pythonEffective,
                pythonAuto,
                pythonConfigured = !string.IsNullOrEmpty(s.PythonPath),
                browser = browserEffective,
                browserAuto,
                browserConfigured = !string.IsNullOrEmpty(s.BrowserPath),
            },
            limits = new
            {
                hairDensity = new[] { 1, 40 },
                hairPoints = new[] { 4, 96 },
                hairWidth = new[] { 0, 5 },
                hairChainsMax = new[] { 8, 192 },
                hairBonesPerChain = new[] { 4, 32 },
                maxTexSize = new[] { 256, 8192 },
                convertIdleTimeoutSec = new[] { 10, 3600 },
                convertMaxTimeoutSec = new[] { 30, 7200 },
            },
        };
    }

    private static string RequireString(JsonElement v, string field)
    {
        if (v.ValueKind != JsonValueKind.String)
            throw new ArgumentException("字段 " + field + " 需要字符串");
        return v.GetString() ?? "";
    }

    private static bool RequireBool(JsonElement v, string field)
    {
        if (v.ValueKind == JsonValueKind.True) return true;
        if (v.ValueKind == JsonValueKind.False) return false;
        throw new ArgumentException("字段 " + field + " 需要 true 或 false");
    }

    private static int RequireInt(JsonElement v, string field, int min, int max)
    {
        if (v.ValueKind != JsonValueKind.Number || !v.TryGetInt32(out var n))
            throw new ArgumentException("字段 " + field + " 需要整数（" + min + "～" + max + "）");
        if (n < min || n > max)
            throw new ArgumentException("字段 " + field + " 超出范围（" + min + "～" + max + "）");
        return n;
    }

    private static double RequireDouble(JsonElement v, string field, double min, double max)
    {
        if (v.ValueKind != JsonValueKind.Number || !v.TryGetDouble(out var d) || double.IsNaN(d) || double.IsInfinity(d))
            throw new ArgumentException("字段 " + field + " 需要数字（" + min + "～" + max + "）");
        if (d < min || d > max)
            throw new ArgumentException("字段 " + field + " 超出范围（" + min + "～" + max + "）");
        return d;
    }

    private static void MergeSettingsJson(string body, AppSettings target)
    {
        using var doc = JsonDocument.Parse(body);
        if (doc.RootElement.ValueKind != JsonValueKind.Object)
            throw new ArgumentException("请求 JSON 格式错误");
        foreach (var prop in doc.RootElement.EnumerateObject())
        {
            var v = prop.Value;
            switch (prop.Name)
            {
                case "dataDir":
                {
                    var s = RequireString(v, "dataDir").Trim();
                    if (s.Length > 0)
                    {
                        if (!Path.IsPathRooted(s))
                            throw new ArgumentException("数据目录需要完整路径（例如 D:\\Models\\data）");
                        try { s = Path.GetFullPath(s); } catch { throw new ArgumentException("数据目录路径无效"); }
                    }
                    target.DataDir = s;
                    break;
                }
                case "pythonPath":
                {
                    var s = RequireString(v, "pythonPath").Trim().Trim('"');
                    if (s.Length > 0 && !File.Exists(s))
                        throw new ArgumentException("指定的 Python 不存在：" + s);
                    target.PythonPath = s;
                    break;
                }
                case "browserPath":
                {
                    var s = RequireString(v, "browserPath").Trim().Trim('"');
                    if (s.Length > 0 && !File.Exists(s))
                        throw new ArgumentException("指定的浏览器不存在：" + s);
                    target.BrowserPath = s;
                    break;
                }
                case "hairDensity":
                    target.HairDensity = RequireInt(v, "hairDensity", 1, 40);
                    break;
                case "hairPoints":
                    target.HairPoints = RequireInt(v, "hairPoints", 4, 96);
                    break;
                case "hairWidth":
                    target.HairWidth = RequireDouble(v, "hairWidth", 0, 5);
                    break;
                case "hairChainsMax":
                    target.HairChainsMax = RequireInt(v, "hairChainsMax", 8, 192);
                    break;
                case "hairBonesPerChain":
                    target.HairBonesPerChain = RequireInt(v, "hairBonesPerChain", 4, 32);
                    break;
                case "maxTexSize":
                    target.MaxTexSize = RequireInt(v, "maxTexSize", 256, 8192);
                    break;
                case "mirrorX":
                    target.MirrorX = RequireBool(v, "mirrorX");
                    break;
                case "texFlip":
                    target.TexFlip = RequireBool(v, "texFlip");
                    break;
                case "smoothEdges":
                    target.SmoothEdges = RequireBool(v, "smoothEdges");
                    break;
                case "convertIdleTimeoutSec":
                    target.ConvertIdleTimeoutSec = RequireInt(v, "convertIdleTimeoutSec", 10, 3600);
                    break;
                case "convertMaxTimeoutSec":
                    target.ConvertMaxTimeoutSec = RequireInt(v, "convertMaxTimeoutSec", 30, 7200);
                    break;
                case "viewerBackground":
                {
                    var s = RequireString(v, "viewerBackground").Trim();
                    if (s.Length > 0 && !System.Text.RegularExpressions.Regex.IsMatch(s, "^#[0-9a-fA-F]{6}$"))
                        throw new ArgumentException("默认背景色需为 #rrggbb，留空表示使用内置渐变");
                    target.ViewerBackground = s.ToLowerInvariant();
                    break;
                }
                default:
                    break; // ignore unknown fields for forward compatibility
            }
        }
        if (target.ConvertMaxTimeoutSec < target.ConvertIdleTimeoutSec)
            throw new ArgumentException("最长时限（convertMaxTimeoutSec）不能小于无进度超时时间（convertIdleTimeoutSec）");
    }

    private object HandleListModels(HttpListenerRequest req)
    {
        var all = _library.ListAll();
        var q = req.QueryString["q"] ?? "";
        var sort = (req.QueryString["sort"] ?? "imported").ToLowerInvariant();
        var source = (req.QueryString["source"] ?? "all").ToLowerInvariant();

        IEnumerable<ModelSummary> items = all;
        if (!string.IsNullOrWhiteSpace(q))
        {
            var term = q.Trim();
            items = items.Where(m =>
                m.Name.Contains(term, StringComparison.OrdinalIgnoreCase) ||
                m.SourceFile.Contains(term, StringComparison.OrdinalIgnoreCase));
        }
        if (source == "glb" || source == "p2c")
        {
            items = items.Where(m => string.Equals(m.SourceType, source, StringComparison.OrdinalIgnoreCase));
        }

        items = sort switch
        {
            "name" => items.OrderBy(m => m.Name, StringComparer.OrdinalIgnoreCase).ThenByDescending(m => m.ImportedAt),
            "size" => items.OrderByDescending(m => m.Glb?.Bytes ?? 0).ThenByDescending(m => m.ImportedAt),
            _ => items.OrderByDescending(m => m.ImportedAt),
        };

        var list = items.ToList();
        return new
        {
            items = list,
            total = all.Count,
            matched = list.Count,
            counts = new
            {
                all = all.Count,
                glb = all.Count(m => m.SourceType == "glb"),
                p2c = all.Count(m => m.SourceType == "p2c"),
            },
        };
    }

    private static Task NotFoundModelAsync(HttpListenerResponse res) =>
        WriteJsonAsync(res, 404, new { error = "模型不存在" });

    private static Task MethodNotAllowedAsync(HttpListenerResponse res) =>
        WriteJsonAsync(res, 405, new { error = "请求方法不支持" });

    private static async Task<string> ReadBodyAsync(HttpListenerRequest req, int maxBytes = 64 * 1024)
    {
        if (req.ContentLength64 > maxBytes)
            throw new ArgumentException("请求体过大");
        using var ms = new MemoryStream();
        var buf = new byte[4096];
        int n;
        while ((n = await req.InputStream.ReadAsync(buf, 0, buf.Length)) > 0)
        {
            ms.Write(buf, 0, n);
            if (ms.Length > maxBytes) throw new ArgumentException("请求体过大");
        }
        return Encoding.UTF8.GetString(ms.ToArray());
    }

    private bool IsAuthorized(HttpListenerRequest req)
    {
        var header = req.Headers["X-MB-Token"];
        if (!string.IsNullOrEmpty(header) && FixedEquals(header, Token)) return true;
        var query = req.QueryString["t"];
        return !string.IsNullOrEmpty(query) && FixedEquals(query, Token);
    }

    private static bool FixedEquals(string a, string b)
    {
        var ba = Encoding.UTF8.GetBytes(a);
        var bb = Encoding.UTF8.GetBytes(b);
        return ba.Length == bb.Length && CryptographicOperations.FixedTimeEquals(ba, bb);
    }

    // ----------------------------------------------------------- pages/static --

    private string InjectToken(string html) =>
        html.Replace("<!--MB_TOKEN-->", "<script>window.__MB_TOKEN__=\"" + Token + "\";</script>");

    private async Task ServeViewerAsync(HttpListenerContext ctx, string path)
    {
        var res = ctx.Response;
        var method = ctx.Request.HttpMethod.ToUpperInvariant();
        if (method != "GET" && method != "HEAD")
        {
            await MethodNotAllowedAsync(res);
            return;
        }
        var id = path["/view/".Length..].Trim('/');
        if (!LibraryStore.IsValidId(id))
        {
            await WriteJsonAsync(res, 404, new { error = "模型不存在" });
            return;
        }
        var page = Path.Combine(_webRoot, "viewer.html");
        if (!File.Exists(page))
        {
            await WriteJsonAsync(res, 404, new { error = "查看页文件缺失" });
            return;
        }
        await WriteHtmlAsync(res, await File.ReadAllTextAsync(page, Encoding.UTF8), method == "HEAD");
    }

    private async Task ServeStaticAsync(HttpListenerContext ctx, string path)
    {
        var req = ctx.Request;
        var res = ctx.Response;
        if (!string.Equals(req.HttpMethod, "GET", StringComparison.OrdinalIgnoreCase) &&
            !string.Equals(req.HttpMethod, "HEAD", StringComparison.OrdinalIgnoreCase))
        {
            await MethodNotAllowedAsync(res);
            return;
        }

        if (path == "/") path = "/index.html";
        var rel = path.TrimStart('/').Replace('/', Path.DirectorySeparatorChar);
        if (rel.Contains("..", StringComparison.Ordinal) || Path.IsPathRooted(rel))
        {
            await WriteJsonAsync(res, 400, new { error = "非法路径" });
            return;
        }
        var full = Path.GetFullPath(Path.Combine(_webRoot, rel));
        if (!IsInside(full, _webRoot))
        {
            await WriteJsonAsync(res, 403, new { error = "禁止访问" });
            return;
        }
        if (!File.Exists(full))
        {
            await WriteJsonAsync(res, 404, new { error = "资源不存在" });
            return;
        }

        var ext = Path.GetExtension(full).ToLowerInvariant();
        if (ext == ".html")
        {
            await WriteHtmlAsync(res, await File.ReadAllTextAsync(full, Encoding.UTF8), req.HttpMethod == "HEAD");
            return;
        }
        await ServeFileAsync(res, full, MimeFor(ext), "no-cache", req.HttpMethod == "HEAD");
    }

    private async Task WriteHtmlAsync(HttpListenerResponse res, string html, bool headOnly)
    {
        var bytes = Encoding.UTF8.GetBytes(InjectToken(html));
        res.StatusCode = 200;
        res.ContentType = "text/html; charset=utf-8";
        res.Headers["Cache-Control"] = "no-store";
        res.ContentLength64 = bytes.Length;
        if (!headOnly) await res.OutputStream.WriteAsync(bytes);
        res.Close();
    }

    private static async Task ServeFileAsync(HttpListenerResponse res, string fullPath, string mime,
        string cache = "no-store", bool headOnly = false)
    {
        if (!File.Exists(fullPath))
        {
            await WriteJsonAsync(res, 404, new { error = "文件不存在" });
            return;
        }
        var info = new FileInfo(fullPath);
        res.StatusCode = 200;
        res.ContentType = mime;
        res.Headers["Cache-Control"] = cache;
        res.ContentLength64 = info.Length;
        if (headOnly)
        {
            res.Close();
            return;
        }
        await using var fs = new FileStream(fullPath, FileMode.Open, FileAccess.Read, FileShare.Read,
            64 * 1024, FileOptions.Asynchronous | FileOptions.SequentialScan);
        await fs.CopyToAsync(res.OutputStream, 64 * 1024);
        res.Close();
    }

    /// <summary>Serve a file with single-range support so audio elements can loop and seek reliably.</summary>
    private static async Task ServeFileRangeAsync(HttpListenerContext ctx, string fullPath, string mime)
    {
        var req = ctx.Request;
        var res = ctx.Response;
        if (!File.Exists(fullPath))
        {
            await WriteJsonAsync(res, 404, new { error = "文件不存在" });
            return;
        }
        var total = new FileInfo(fullPath).Length;
        long start = 0, end = total - 1;
        var partial = false;
        var range = req.Headers["Range"];
        if (!string.IsNullOrEmpty(range) && range.StartsWith("bytes=", StringComparison.OrdinalIgnoreCase))
        {
            var spec = range["bytes=".Length..].Split(',')[0].Trim();
            var dash = spec.IndexOf('-');
            if (dash >= 0)
            {
                var a = spec[..dash].Trim();
                var b = spec[(dash + 1)..].Trim();
                if (a.Length == 0 && long.TryParse(b, out var suffix) && suffix > 0)
                {
                    start = Math.Max(0, total - suffix);
                    end = total - 1;
                    partial = true;
                }
                else if (long.TryParse(a, out var sa))
                {
                    start = sa;
                    end = b.Length > 0 && long.TryParse(b, out var sb) ? sb : total - 1;
                    if (end >= total) end = total - 1;
                    partial = true;
                }
            }
        }
        if (total <= 0 || (partial && (start < 0 || start > end || start >= total)))
        {
            res.StatusCode = 416;
            res.Headers["Content-Range"] = "bytes */" + total;
            res.ContentLength64 = 0;
            res.Close();
            return;
        }
        var len = end - start + 1;
        res.StatusCode = partial ? 206 : 200;
        res.ContentType = mime;
        res.Headers["Accept-Ranges"] = "bytes";
        if (partial) res.Headers["Content-Range"] = "bytes " + start + "-" + end + "/" + total;
        res.Headers["Cache-Control"] = "no-store";
        res.ContentLength64 = len;
        if (string.Equals(req.HttpMethod, "HEAD", StringComparison.OrdinalIgnoreCase))
        {
            res.Close();
            return;
        }
        await using var fs = new FileStream(fullPath, FileMode.Open, FileAccess.Read, FileShare.Read,
            64 * 1024, FileOptions.Asynchronous | FileOptions.SequentialScan);
        fs.Seek(start, SeekOrigin.Begin);
        var buf = new byte[64 * 1024];
        long remaining = len;
        while (remaining > 0)
        {
            var want = (int)Math.Min(buf.Length, remaining);
            var n = await fs.ReadAsync(buf.AsMemory(0, want));
            if (n <= 0) break;
            await res.OutputStream.WriteAsync(buf.AsMemory(0, n));
            remaining -= n;
        }
        res.Close();
    }

    private static bool IsInside(string fullPath, string root)
    {
        var rootWithSep = root.EndsWith(Path.DirectorySeparatorChar) ? root : root + Path.DirectorySeparatorChar;
        return fullPath.StartsWith(rootWithSep, StringComparison.OrdinalIgnoreCase);
    }

    private static string MimeFor(string ext) => ext switch
    {
        ".html" or ".htm" => "text/html",
        ".css" => "text/css",
        ".js" => "application/javascript",
        ".json" => "application/json",
        ".png" => "image/png",
        ".jpg" or ".jpeg" => "image/jpeg",
        ".svg" => "image/svg+xml",
        ".ico" => "image/x-icon",
        ".glb" => "model/gltf-binary",
        ".gltf" => "model/gltf+json",
        ".wasm" => "application/wasm",
        _ => "application/octet-stream",
    };

    private static async Task WriteJsonAsync(HttpListenerResponse res, int status, object payload)
    {
        var json = JsonSerializer.Serialize(payload, new JsonSerializerOptions
        {
            Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        });
        var bytes = Encoding.UTF8.GetBytes(json);
        res.StatusCode = status;
        res.ContentType = "application/json; charset=utf-8";
        res.Headers["Cache-Control"] = "no-store";
        res.ContentLength64 = bytes.Length;
        await res.OutputStream.WriteAsync(bytes);
        res.Close();
    }

    public async ValueTask DisposeAsync()
    {
        try { await _import.DisposeAsync(); } catch { /* ignore */ }
        try { _cts.Cancel(); } catch { }
        try { _listener.Stop(); } catch { }
        try { _listener.Close(); } catch { }
        _cts.Dispose();
    }
}
