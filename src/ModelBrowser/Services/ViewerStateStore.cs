using System.Text;
using System.Text.Json;

namespace ModelBrowser.Services;

public sealed class ViewerStateItem
{
    public string Name { get; set; } = "";
    public List<string> Visible { get; set; } = new();
}

/// <summary>Per-model viewer UI state: hidden materials, saved visibility states, panel fold.</summary>
public sealed class ViewerStateData
{
    public List<string> Hidden { get; set; } = new();
    public List<ViewerStateItem> States { get; set; } = new();
    public bool Collapsed { get; set; }
}

/// <summary>
/// Persists the viewer's UI state in models/&lt;id&gt;/viewer.json. The page
/// origin changes every run (random loopback port), so browser localStorage
/// cannot carry states across restarts; they are stored next to the model.
/// </summary>
public sealed class ViewerStateStore
{
    private const int MaxNames = 500;
    private const int MaxStates = 20;
    private const int MaxNameLen = 160;
    private readonly object _gate = new();
    private readonly string _modelsRoot;
    private readonly Action<string>? _log;

    public ViewerStateStore(string dataRoot, Action<string>? log = null)
    {
        _modelsRoot = Path.Combine(Path.GetFullPath(dataRoot), "models");
        _log = log;
    }

    private string ModelPath(string id) => Path.Combine(_modelsRoot, id, "viewer.json");

    public ViewerStateData Get(string id)
    {
        lock (_gate)
        {
            var path = ModelPath(id);
            if (!File.Exists(path)) return new ViewerStateData();
            try
            {
                var raw = JsonSerializer.Deserialize<ViewerStateData>(
                    File.ReadAllText(path, Encoding.UTF8), AtomicFile.JsonRead);
                var error = "配置为空";
                if (raw != null && TryNormalize(raw, out var clean, out error)) return clean!;
                _log?.Invoke("viewer state ignored " + id + ": " + error);
            }
            catch (Exception ex)
            {
                _log?.Invoke("viewer state unreadable " + id + ": " + ex.Message);
            }
            return new ViewerStateData();
        }
    }

    public ViewerStateData Save(string id, string json)
    {
        ViewerStateData? raw;
        try
        {
            raw = JsonSerializer.Deserialize<ViewerStateData>(json, AtomicFile.JsonRead);
        }
        catch (JsonException ex)
        {
            throw new ArgumentException("查看页状态 JSON 解析失败：" + ex.Message);
        }
        if (!TryNormalize(raw, out var clean, out var error)) throw new ArgumentException(error);
        lock (_gate)
        {
            var path = ModelPath(id);
            if (clean!.Hidden.Count == 0 && clean.States.Count == 0 && !clean.Collapsed)
            {
                if (File.Exists(path)) File.Delete(path);
            }
            else
            {
                AtomicFile.WriteJson(path, clean);
            }
        }
        return clean;
    }

    public ViewerStateData Clear(string id)
    {
        lock (_gate)
        {
            var path = ModelPath(id);
            if (File.Exists(path)) File.Delete(path);
        }
        _log?.Invoke("cleared viewer state " + id);
        return new ViewerStateData();
    }

    public static bool TryNormalize(ViewerStateData? raw, out ViewerStateData? normalized, out string error)
    {
        normalized = null;
        error = "";
        if (raw == null)
        {
            error = "配置为空";
            return false;
        }
        var hidden = NormalizeNames(raw.Hidden, out var e1);
        if (e1.Length > 0) { error = e1; return false; }
        var srcStates = raw.States ?? new List<ViewerStateItem>();
        if (srcStates.Count > MaxStates)
        {
            error = "状态数量过多（上限 " + MaxStates + "）";
            return false;
        }
        var states = new List<ViewerStateItem>();
        foreach (var st in srcStates)
        {
            if (st == null) continue;
            var name = (st.Name ?? "").Trim();
            if (name.Length == 0 || name.Length > 40)
            {
                error = "状态名称无效";
                return false;
            }
            var vis = NormalizeNames(st.Visible, out var e2);
            if (e2.Length > 0) { error = "状态「" + name + "」" + e2; return false; }
            states.Add(new ViewerStateItem { Name = name, Visible = vis });
        }
        normalized = new ViewerStateData { Hidden = hidden, States = states, Collapsed = raw.Collapsed };
        return true;
    }

    private static List<string> NormalizeNames(IEnumerable<string>? src, out string error)
    {
        error = "";
        var list = new List<string>();
        if (src == null) return list;
        foreach (var n in src)
        {
            var s = (n ?? "").Trim();
            if (s.Length == 0) continue;
            if (s.Length > MaxNameLen) { error = "材质名称过长"; return new List<string>(); }
            if (!list.Contains(s)) list.Add(s);
            if (list.Count > MaxNames) { error = "材质数量过多（上限 " + MaxNames + "）"; return new List<string>(); }
        }
        return list;
    }
}
