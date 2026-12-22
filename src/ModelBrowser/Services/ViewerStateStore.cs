using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace ModelBrowser.Services;

public sealed class ViewerStateItem
{
    public string Name { get; set; } = "";
    public List<string> Visible { get; set; } = new();
}

/// <summary>Per-model viewer UI state: hidden materials, saved visibility states, panel fold, hair physics tuning.</summary>
public sealed class ViewerStateData
{
    public List<string> Hidden { get; set; } = new();
    public List<ViewerStateItem> States { get; set; } = new();
    public bool Collapsed { get; set; }
    public HairConfig? Hair { get; set; }
}

/// <summary>Outcome of pasting copied visibility states onto another model.</summary>
public sealed class ViewerStatePasteResult
{
    public int Applied { get; set; }
    public List<string> States { get; set; } = new();
    public List<string> Skipped { get; set; } = new();
    public List<string> Missing { get; set; } = new();
}

/// <summary>Outcome of pasting copied hair physics settings onto another model.</summary>
public sealed class HairPasteResult
{
    public bool Applied { get; set; }
    public bool SkippedNoHair { get; set; }
    public int CurvesApplied { get; set; }
    public List<string> CurveMaterials { get; set; } = new();
    public List<string> CurvesUnmatched { get; set; } = new();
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
            if (clean!.Hidden.Count == 0 && clean.States.Count == 0 && !clean.Collapsed && clean.Hair == null)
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

    /// <summary>
    /// Apply copied visibility states (tags from another model's viewer) to the
    /// materials on this model that share the same material name. States with
    /// at least one matching material are upserted by state name; states whose
    /// visible materials all miss on this model are skipped. Existing target
    /// states not mentioned in the copy are kept.
    /// </summary>
    public ViewerStatePasteResult PasteStates(string id, string json, ISet<string> targetNames)
    {
        ViewerStateData? incoming;
        try
        {
            incoming = JsonSerializer.Deserialize<ViewerStateData>(json, AtomicFile.JsonRead);
        }
        catch (JsonException ex)
        {
            throw new ArgumentException("状态配置 JSON 解析失败：" + ex.Message);
        }
        var srcStates = incoming?.States ?? new List<ViewerStateItem>();
        if (srcStates.Count > MaxStates)
        {
            throw new ArgumentException("状态数量过多（上限 " + MaxStates + "）");
        }
        var result = new ViewerStatePasteResult();
        lock (_gate)
        {
            var current = Get(id);
            var merged = new List<ViewerStateItem>(current.States);
            foreach (var st in srcStates)
            {
                if (st == null) continue;
                var name = (st.Name ?? "").Trim();
                if (name.Length == 0 || name.Length > 40)
                {
                    throw new ArgumentException("状态名称无效");
                }
                var vis = new List<string>();
                foreach (var raw in st.Visible ?? new List<string>())
                {
                    var s = (raw ?? "").Trim();
                    if (s.Length == 0) continue;
                    if (targetNames.Contains(s))
                    {
                        if (!vis.Contains(s)) vis.Add(s);
                    }
                    else if (!result.Missing.Contains(s))
                    {
                        result.Missing.Add(s);
                    }
                }
                if (vis.Count == 0)
                {
                    result.Skipped.Add(name);
                    continue;
                }
                var at = merged.FindIndex(x => x.Name == name);
                if (at >= 0)
                {
                    merged[at] = new ViewerStateItem { Name = name, Visible = vis };
                }
                else if (merged.Count >= MaxStates)
                {
                    result.Skipped.Add(name);
                    continue;
                }
                else
                {
                    merged.Add(new ViewerStateItem { Name = name, Visible = vis });
                }
                result.States.Add(name);
                result.Applied++;
            }
            if (result.Applied > 0)
            {
                current.States = merged;
                var path = ModelPath(id);
                if (merged.Count == 0 && current.Hidden.Count == 0 && !current.Collapsed && current.Hair == null)
                {
                    if (File.Exists(path)) File.Delete(path);
                }
                else
                {
                    AtomicFile.WriteJson(path, current);
                }
                _log?.Invoke("pasted viewer states " + id + " applied=" + result.Applied +
                             " skipped=" + result.Skipped.Count);
            }
        }
        return result;
    }

    private static readonly Regex HairMaterialPattern = new("^hair(\\d+)", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    /// <summary>Hair physics attaches to GLB materials named hairNN...; NN is the viewer's hair system index.</summary>
    public static bool TryGetHairSystem(string? materialName, out int system)
    {
        system = -1;
        if (string.IsNullOrWhiteSpace(materialName)) return false;
        var m = HairMaterialPattern.Match(materialName.Trim());
        if (!m.Success) return false;
        return int.TryParse(m.Groups[1].Value, out system) && system >= 0;
    }

    /// <summary>
    /// Apply copied hair physics settings to this model's viewer state: the global
    /// physics parameters are replaced, and each copied per-material stiffness curve
    /// is written only to a hair material on this model with the same material id
    /// (GLB material name). Curves whose material id is missing are reported and
    /// skipped; target hair materials without a matching source curve keep theirs.
    /// </summary>
    public HairPasteResult PasteHair(string id, string json, IReadOnlyCollection<string>? sourceMaterials, IReadOnlyCollection<string>? targetMaterials)
    {
        ViewerStateData? incoming;
        try
        {
            incoming = JsonSerializer.Deserialize<ViewerStateData>(json, AtomicFile.JsonRead);
        }
        catch (JsonException ex)
        {
            throw new ArgumentException("头发物理配置 JSON 解析失败：" + ex.Message);
        }
        var sourceHair = incoming?.Hair;
        var result = new HairPasteResult();
        if (sourceHair == null) return result;

        var targetNames = new HashSet<string>(StringComparer.Ordinal);
        var targetHair = new List<(string Name, int System)>();
        if (targetMaterials != null)
        {
            foreach (var raw in targetMaterials)
            {
                var name = (raw ?? "").Trim();
                if (name.Length == 0) continue;
                targetNames.Add(name);
                if (TryGetHairSystem(name, out int sys)) targetHair.Add((name, sys));
            }
        }
        if (targetHair.Count == 0)
        {
            result.SkippedNoHair = true;
            return result;
        }

        var norm = HairConfig.Normalize(sourceHair);
        var sourceBySystem = new Dictionary<int, List<string>>();
        if (sourceMaterials != null)
        {
            foreach (var raw in sourceMaterials)
            {
                var name = (raw ?? "").Trim();
                if (name.Length == 0 || !TryGetHairSystem(name, out int sys)) continue;
                if (!sourceBySystem.TryGetValue(sys, out var list))
                {
                    list = new List<string>();
                    sourceBySystem[sys] = list;
                }
                if (!list.Contains(name)) list.Add(name);
            }
        }

        lock (_gate)
        {
            var current = Get(id);
            var curves = new Dictionary<string, double[]>();
            if (current.Hair?.Curves != null)
            {
                foreach (var kv in current.Hair.Curves) curves[kv.Key] = kv.Value.ToArray();
            }
            if (norm.Curves != null)
            {
                foreach (var kv in norm.Curves)
                {
                    if (!int.TryParse(kv.Key, out int sys) || kv.Value == null) continue;
                    if (sourceBySystem.TryGetValue(sys, out var srcNames))
                    {
                        foreach (var srcName in srcNames)
                        {
                            if (targetNames.Contains(srcName) && TryGetHairSystem(srcName, out int targetSys))
                            {
                                curves[targetSys.ToString()] = kv.Value.ToArray();
                                if (!result.CurveMaterials.Contains(srcName)) result.CurveMaterials.Add(srcName);
                                result.CurvesApplied++;
                            }
                            else if (!result.CurvesUnmatched.Contains(srcName))
                            {
                                result.CurvesUnmatched.Add(srcName);
                            }
                        }
                    }
                    else
                    {
                        // Source GLB unavailable: fall back to the same hair system index
                        // when the target has exactly one hair material for it.
                        var matches = targetHair.Where(x => x.System == sys).Select(x => x.Name).ToList();
                        if (matches.Count == 1)
                        {
                            curves[sys.ToString()] = kv.Value.ToArray();
                            if (!result.CurveMaterials.Contains(matches[0])) result.CurveMaterials.Add(matches[0]);
                            result.CurvesApplied++;
                        }
                        else
                        {
                            var key = "hair" + sys.ToString("00");
                            if (!result.CurvesUnmatched.Contains(key)) result.CurvesUnmatched.Add(key);
                        }
                    }
                }
            }

            var merged = new HairConfig
            {
                Gravity = norm.Gravity,
                Weight = norm.Weight,
                Air = norm.Air,
                Swing = norm.Swing,
                Collide = norm.Collide,
                HeadRadius = norm.HeadRadius,
                BodyRadius = norm.BodyRadius,
                Curves = curves.Count > 0 ? curves : null,
            };
            current.Hair = merged;
            var path = ModelPath(id);
            if (current.Hidden.Count == 0 && current.States.Count == 0 && !current.Collapsed && current.Hair == null)
            {
                if (File.Exists(path)) File.Delete(path);
            }
            else
            {
                AtomicFile.WriteJson(path, current);
            }
            result.Applied = true;
        }
        _log?.Invoke("pasted hair physics " + id + " curves=" + result.CurvesApplied +
                     " unmatched=" + result.CurvesUnmatched.Count);
        return result;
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
        normalized = new ViewerStateData
        {
            Hidden = hidden,
            States = states,
            Collapsed = raw.Collapsed,
            Hair = raw.Hair == null ? null : HairConfig.Normalize(raw.Hair)
        };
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
