using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace ModelBrowser.Services;

public sealed class LightEntry
{
    public string Id { get; set; } = "";
    public double M { get; set; } = 1;
    public string C { get; set; } = "#ffffff";
}

public sealed class LightingConfig
{
    public int Version { get; set; } = 1;
    public List<LightEntry> Lights { get; set; } = new();
    public double Ambient { get; set; } = 1;
    public double Exposure { get; set; } = 0.94;
}

/// <summary>Effective lighting for a model plus where it came from.</summary>
public sealed class LightingState
{
    public string Source { get; set; } = "builtin"; // model | global | builtin
    public LightingConfig Config { get; set; } = new();
    public LightingConfig Builtin { get; set; } = new();
    public bool HasModel { get; set; }
    public bool HasGlobal { get; set; }
    public List<string> Warnings { get; set; } = new();
}

/// <summary>
/// Reads and writes lighting presets. Model presets live in
/// models/&lt;id&gt;/lighting.json, the shared default in config/lighting.default.json.
/// Priority on resolve: model > global > builtin. Invalid files are ignored with a warning.
/// </summary>
public sealed class LightingStore
{
    private static readonly string[] LightOrder = { "key", "fill", "rim", "top" };
    private static readonly Regex HexRx = new("^#[0-9a-fA-F]{6}$", RegexOptions.Compiled);
    private readonly object _gate = new();
    private readonly string _modelsRoot;
    private readonly string _globalPath;
    private readonly Action<string>? _log;

    public LightingStore(string dataRoot, Action<string>? log = null)
    {
        var root = Path.GetFullPath(dataRoot);
        _modelsRoot = Path.Combine(root, "models");
        _globalPath = Path.Combine(root, "config", "lighting.default.json");
        _log = log;
        Directory.CreateDirectory(Path.GetDirectoryName(_globalPath)!);
    }

    public static LightingConfig CreateBuiltin() => new()
    {
        Version = 1,
        Ambient = 1,
        Exposure = 0.94,
        Lights = new List<LightEntry>
        {
            new() { Id = "key", M = 1, C = "#fff0dc" },
            new() { Id = "fill", M = 1, C = "#b9d0ff" },
            new() { Id = "rim", M = 1, C = "#d8e5ff" },
            new() { Id = "top", M = 1, C = "#fff7ec" },
        },
    };

    private string ModelPath(string id) => Path.Combine(_modelsRoot, id, "lighting.json");

    public LightingState Resolve(string id)
    {
        var state = new LightingState
        {
            Builtin = Clone(CreateBuiltin()),
            HasGlobal = File.Exists(_globalPath),
            HasModel = File.Exists(ModelPath(id)),
        };

        LightingConfig? global = null;
        string? globalWarning = null;
        if (state.HasGlobal)
        {
            if (TryLoadFile(_globalPath, out var g, out globalWarning)) global = g;
        }
        if (globalWarning != null) state.Warnings.Add(globalWarning);

        if (state.HasModel)
        {
            if (TryLoadFile(ModelPath(id), out var m, out var modelWarning))
            {
                state.Source = "model";
                state.Config = m!;
                return state;
            }
            if (modelWarning != null) state.Warnings.Insert(0, modelWarning);
        }

        if (global != null)
        {
            state.Source = "global";
            state.Config = global;
            return state;
        }

        state.Source = "builtin";
        state.Config = Clone(state.Builtin);
        return state;
    }

    public LightingState GetGlobal()
    {
        var state = new LightingState
        {
            Builtin = Clone(CreateBuiltin()),
            HasGlobal = File.Exists(_globalPath),
            HasModel = false,
        };
        string? warning = null;
        if (state.HasGlobal && TryLoadFile(_globalPath, out var g, out warning))
        {
            state.Source = "global";
            state.Config = g!;
            return state;
        }
        if (warning != null) state.Warnings.Add(warning);
        state.Source = "builtin";
        state.Config = Clone(state.Builtin);
        return state;
    }

    public LightingState SaveModel(string id, string json)
    {
        var cfg = ParseAndNormalize(json);
        lock (_gate)
        {
            AtomicFile.WriteJson(ModelPath(id), cfg);
        }
        _log?.Invoke("saved model lighting " + id);
        return Resolve(id);
    }

    public LightingState ClearModel(string id)
    {
        lock (_gate)
        {
            var path = ModelPath(id);
            if (File.Exists(path)) File.Delete(path);
        }
        _log?.Invoke("cleared model lighting " + id);
        return Resolve(id);
    }

    public LightingState SaveGlobal(string json)
    {
        var cfg = ParseAndNormalize(json);
        lock (_gate)
        {
            AtomicFile.WriteJson(_globalPath, cfg);
        }
        _log?.Invoke("saved global lighting");
        return GetGlobal();
    }

    private static LightingConfig ParseAndNormalize(string json)
    {
        LightingConfig? raw;
        try
        {
            raw = JsonSerializer.Deserialize<LightingConfig>(json, AtomicFile.JsonRead);
        }
        catch (JsonException ex)
        {
            throw new ArgumentException("光照配置 JSON 解析失败：" + ex.Message);
        }
        if (!TryNormalize(raw, out var cfg, out var error))
            throw new ArgumentException(error);
        return cfg!;
    }

    private bool TryLoadFile(string path, out LightingConfig? cfg, out string? warning)
    {
        cfg = null;
        warning = null;
        try
        {
            var raw = JsonSerializer.Deserialize<LightingConfig>(File.ReadAllText(path, Encoding.UTF8), AtomicFile.JsonRead);
            if (TryNormalize(raw, out var normalized, out var error))
            {
                cfg = normalized;
                return true;
            }
            warning = "光照配置无效，已忽略（" + error + "）";
        }
        catch (Exception ex)
        {
            warning = "光照配置无法读取，已忽略（" + ex.Message + "）";
        }
        _log?.Invoke("lighting ignored " + path + ": " + warning);
        return false;
    }

    public static bool TryNormalize(LightingConfig? raw, out LightingConfig? normalized, out string error)
    {
        normalized = null;
        error = "";
        if (raw == null)
        {
            error = "配置为空";
            return false;
        }
        if (raw.Lights == null || raw.Lights.Count != LightOrder.Length)
        {
            error = "lights 需要正好 4 项（key / fill / rim / top）";
            return false;
        }
        var byId = new Dictionary<string, LightEntry>(StringComparer.Ordinal);
        foreach (var l in raw.Lights)
        {
            if (l == null || string.IsNullOrEmpty(l.Id) || Array.IndexOf(LightOrder, l.Id) < 0)
            {
                error = "包含未知的灯光 id";
                return false;
            }
            if (byId.ContainsKey(l.Id))
            {
                error = "灯光 id 重复：" + l.Id;
                return false;
            }
            if (double.IsNaN(l.M) || double.IsInfinity(l.M) || l.M < 0 || l.M > 3)
            {
                error = "灯光 " + l.Id + " 亮度需在 0~3";
                return false;
            }
            if (string.IsNullOrEmpty(l.C) || !HexRx.IsMatch(l.C))
            {
                error = "灯光 " + l.Id + " 颜色需为 #rrggbb";
                return false;
            }
            byId[l.Id] = l;
        }
        foreach (var id in LightOrder)
        {
            if (!byId.ContainsKey(id))
            {
                error = "缺少灯光：" + id;
                return false;
            }
        }
        if (double.IsNaN(raw.Ambient) || raw.Ambient < 0 || raw.Ambient > 3)
        {
            error = "环境光需在 0~3";
            return false;
        }
        if (double.IsNaN(raw.Exposure) || raw.Exposure < 0.3 || raw.Exposure > 2.0)
        {
            error = "曝光需在 0.3~2.0";
            return false;
        }

        normalized = new LightingConfig
        {
            Version = 1,
            Ambient = Math.Round(raw.Ambient, 4),
            Exposure = Math.Round(raw.Exposure, 4),
            Lights = LightOrder.Select(id => new LightEntry
            {
                Id = id,
                M = Math.Round(byId[id].M, 4),
                C = byId[id].C.ToLowerInvariant(),
            }).ToList(),
        };
        return true;
    }

    private static LightingConfig Clone(LightingConfig c) => new()
    {
        Version = c.Version,
        Ambient = c.Ambient,
        Exposure = c.Exposure,
        Lights = c.Lights.Select(l => new LightEntry { Id = l.Id, M = l.M, C = l.C }).ToList(),
    };
}
