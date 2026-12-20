using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ModelBrowser.Services;

/// <summary>Per-material look overrides edited in the viewer. Null means "use the model value".</summary>
public sealed class MaterialOverride
{
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? Opacity { get; set; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? Roughness { get; set; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? Metalness { get; set; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? Reflect { get; set; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? Tip { get; set; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? Root { get; set; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public double? Mid { get; set; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public string? Group { get; set; }
}

public static class MaterialGroups
{
    public static readonly string[] All = { "头发", "皮肤", "衣服", "五官", "其他" };
}

public sealed class MaterialOverridesConfig
{
    public int Version { get; set; } = 1;
    public Dictionary<string, MaterialOverride> Overrides { get; set; } = new();
}

/// <summary>Outcome of pasting copied overrides onto another model.</summary>
public sealed class MaterialPasteResult
{
    public int Applied { get; set; }
    public List<string> Matched { get; set; } = new();
    public List<string> Unmatched { get; set; } = new();
    public MaterialOverridesConfig Config { get; set; } = new();
}

/// <summary>
/// Stores per-model material overrides in models/&lt;id&gt;/materials.json, keyed by
/// material name. Bound to the model folder, so it follows re-imports, rename and
/// deletion; a missing or unreadable file simply means "no overrides".
/// </summary>
public sealed class MaterialStore
{
    private const int MaxEntries = 500;
    private readonly object _gate = new();
    private readonly string _modelsRoot;
    private readonly Action<string>? _log;

    public MaterialStore(string dataRoot, Action<string>? log = null)
    {
        _modelsRoot = Path.Combine(Path.GetFullPath(dataRoot), "models");
        _log = log;
    }

    private string ModelPath(string id) => Path.Combine(_modelsRoot, id, "materials.json");

    public MaterialOverridesConfig Get(string id)
    {
        var path = ModelPath(id);
        lock (_gate)
        {
            if (!File.Exists(path)) return new MaterialOverridesConfig();
            try
            {
                var raw = JsonSerializer.Deserialize<MaterialOverridesConfig>(
                    File.ReadAllText(path, Encoding.UTF8), AtomicFile.JsonRead);
                if (TryNormalize(raw, out var cfg, out var error)) return cfg!;
                _log?.Invoke("materials ignored " + id + ": " + error);
            }
            catch (Exception ex)
            {
                _log?.Invoke("materials unreadable " + id + ": " + ex.Message);
            }
            return new MaterialOverridesConfig();
        }
    }

    public MaterialOverridesConfig Save(string id, string json)
    {
        var cfg = ParseAndNormalize(json);
        lock (_gate)
        {
            if (cfg.Overrides.Count == 0)
            {
                var path = ModelPath(id);
                if (File.Exists(path)) File.Delete(path);
            }
            else
            {
                AtomicFile.WriteJson(ModelPath(id), cfg);
            }
        }
        _log?.Invoke("saved material overrides " + id + " count=" + cfg.Overrides.Count);
        return cfg;
    }

    public MaterialOverridesConfig Clear(string id)
    {
        lock (_gate)
        {
            var path = ModelPath(id);
            if (File.Exists(path)) File.Delete(path);
        }
        _log?.Invoke("cleared material overrides " + id);
        return new MaterialOverridesConfig();
    }

    /// <summary>
    /// Apply copied overrides to this model's materials that share the same
    /// material id (GLB material name). Other existing overrides are kept;
    /// ids not present on this model are reported and skipped.
    /// </summary>
    public MaterialPasteResult Paste(string id, string json, ISet<string> targetNames)
    {
        var incoming = ParseAndNormalize(json);
        var result = new MaterialPasteResult();
        lock (_gate)
        {
            var current = Get(id);
            var merged = new Dictionary<string, MaterialOverride>(StringComparer.Ordinal);
            foreach (var pair in current.Overrides) merged[pair.Key] = pair.Value;
            foreach (var pair in incoming.Overrides.OrderBy(p => p.Key, StringComparer.Ordinal))
            {
                if (targetNames.Contains(pair.Key))
                {
                    merged[pair.Key] = pair.Value;
                    result.Matched.Add(pair.Key);
                }
                else
                {
                    result.Unmatched.Add(pair.Key);
                }
            }
            var cfg = new MaterialOverridesConfig { Version = 1, Overrides = merged };
            var path = ModelPath(id);
            if (merged.Count == 0)
            {
                if (File.Exists(path)) File.Delete(path);
            }
            else
            {
                AtomicFile.WriteJson(path, cfg);
            }
            result.Config = cfg;
            result.Applied = result.Matched.Count;
        }
        _log?.Invoke("pasted material overrides " + id + " applied=" + result.Applied +
                     " unmatched=" + result.Unmatched.Count);
        return result;
    }

    private static MaterialOverridesConfig ParseAndNormalize(string json)
    {
        MaterialOverridesConfig? raw;
        try
        {
            raw = JsonSerializer.Deserialize<MaterialOverridesConfig>(json, AtomicFile.JsonRead);
        }
        catch (JsonException ex)
        {
            throw new ArgumentException("材质配置 JSON 解析失败：" + ex.Message);
        }
        if (!TryNormalize(raw, out var cfg, out var error)) throw new ArgumentException(error);
        return cfg!;
    }

    public static bool TryNormalize(MaterialOverridesConfig? raw, out MaterialOverridesConfig? normalized, out string error)
    {
        normalized = null;
        error = "";
        if (raw == null)
        {
            error = "配置为空";
            return false;
        }
        var src = raw.Overrides ?? new Dictionary<string, MaterialOverride>();
        if (src.Count > MaxEntries)
        {
            error = "材质调整数量过多（上限 " + MaxEntries + "）";
            return false;
        }
        var result = new Dictionary<string, MaterialOverride>(StringComparer.Ordinal);
        foreach (var pair in src)
        {
            var name = (pair.Key ?? "").Trim();
            if (name.Length == 0 || name.Length > 160)
            {
                error = "材质名称无效";
                return false;
            }
            if (pair.Value == null) continue;
            var v = pair.Value;
            var o = new MaterialOverride
            {
                Opacity = NormalizeField(v.Opacity, 0, 1, "opacity", out var e1),
                Roughness = NormalizeField(v.Roughness, 0, 1, "roughness", out var e2),
                Metalness = NormalizeField(v.Metalness, 0, 1, "metalness", out var e3),
                Reflect = NormalizeField(v.Reflect, 0, 4, "reflect", out var e4),
                Tip = NormalizeField(v.Tip, -1, 1, "tip", out var e5),
                Root = NormalizeField(v.Root, -1, 1, "root", out var e6),
                Mid = NormalizeField(v.Mid, -1, 1, "mid", out var e7),
            };
            var fieldError = e1.Length > 0 ? e1 : (e2.Length > 0 ? e2 : (e3.Length > 0 ? e3 :
                (e4.Length > 0 ? e4 : (e5.Length > 0 ? e5 : (e6.Length > 0 ? e6 : e7)))));
            if (fieldError.Length > 0)
            {
                error = "材质「" + name + "」" + fieldError;
                return false;
            }
            var grp = (v.Group ?? "").Trim();
            if (grp.Length > 0)
            {
                if (Array.IndexOf(MaterialGroups.All, grp) < 0)
                {
                    error = "材质「" + name + "」的分组无效（可选：" + string.Join(" / ", MaterialGroups.All) + "）";
                    return false;
                }
                o.Group = grp;
            }
            if (o.Opacity == null && o.Roughness == null && o.Metalness == null && o.Reflect == null &&
                o.Tip == null && o.Root == null && o.Mid == null && o.Group == null)
                continue;
            result[name] = o;
        }
        normalized = new MaterialOverridesConfig { Version = 1, Overrides = result };
        return true;
    }

    private static double? NormalizeField(double? value, double min, double max, string field, out string error)
    {
        error = "";
        if (value == null) return null;
        var v = value.Value;
        if (double.IsNaN(v) || double.IsInfinity(v) || v < min || v > max)
        {
            error = "的 " + field + " 需在 " + min + "~" + max + " 之间";
            return null;
        }
        return Math.Round(v, 4);
    }
}
