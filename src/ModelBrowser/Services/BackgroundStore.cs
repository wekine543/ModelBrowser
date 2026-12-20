using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace ModelBrowser.Services;

/// <summary>Effective viewer background for a model plus where it came from.</summary>
public sealed class BackgroundState
{
    /// <summary>#rrggbb, or null for the built-in dark gradient.</summary>
    public string? Color { get; set; }
    /// <summary>model | default | builtin.</summary>
    public string Source { get; set; } = "builtin";
    /// <summary>Machine-wide default from settings ("" = built-in gradient).</summary>
    public string DefaultColor { get; set; } = "";
}

/// <summary>
/// Viewer background colour. A model can override it in
/// models/&lt;id&gt;/background.json; otherwise the machine default from
/// AppSettings.ViewerBackground applies, and when that is empty the built-in
/// gradient is used. Priority: model &gt; default &gt; builtin.
/// </summary>
public sealed class BackgroundStore
{
    private static readonly Regex HexRx = new("^#[0-9a-fA-F]{6}$", RegexOptions.Compiled);
    private readonly object _gate = new();
    private readonly string _modelsRoot;
    private readonly Action<string>? _log;

    public BackgroundStore(string dataRoot, Action<string>? log = null)
    {
        _modelsRoot = Path.Combine(Path.GetFullPath(dataRoot), "models");
        _log = log;
    }

    private string ModelPath(string id) => Path.Combine(_modelsRoot, id, "background.json");

    private static string Normalize(string? raw)
    {
        var s = (raw ?? "").Trim();
        return HexRx.IsMatch(s) ? s.ToLowerInvariant() : "";
    }

    public BackgroundState Resolve(string id)
    {
        var def = Normalize(AppSettingsStore.Current.ViewerBackground);
        var state = new BackgroundState { DefaultColor = def };
        if (def.Length > 0)
        {
            state.Color = def;
            state.Source = "default";
        }
        lock (_gate)
        {
            var path = ModelPath(id);
            if (!File.Exists(path)) return state;
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(path, Encoding.UTF8),
                    new JsonDocumentOptions { AllowTrailingCommas = true, CommentHandling = JsonCommentHandling.Skip });
                if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                    doc.RootElement.TryGetProperty("color", out var ce) &&
                    ce.ValueKind == JsonValueKind.String)
                {
                    var c = Normalize(ce.GetString());
                    if (c.Length > 0)
                    {
                        state.Color = c;
                        state.Source = "model";
                    }
                }
            }
            catch (Exception ex)
            {
                _log?.Invoke("background ignored " + id + ": " + ex.Message);
            }
        }
        return state;
    }

    /// <summary>Body is {"color":"#rrggbb"} or {"color":""} / null to follow the default.</summary>
    public BackgroundState SaveModel(string id, string json)
    {
        string? rawColor;
        try
        {
            using var doc = JsonDocument.Parse(json);
            if (doc.RootElement.ValueKind != JsonValueKind.Object)
                throw new ArgumentException("请求 JSON 格式错误");
            rawColor = null;
            if (doc.RootElement.TryGetProperty("color", out var ce))
            {
                if (ce.ValueKind == JsonValueKind.String) rawColor = ce.GetString();
                else if (ce.ValueKind != JsonValueKind.Null)
                    throw new ArgumentException("背景色需为 #rrggbb");
            }
        }
        catch (JsonException)
        {
            throw new ArgumentException("请求 JSON 格式错误");
        }
        var color = Normalize(rawColor);
        if (!string.IsNullOrWhiteSpace(rawColor) && color.Length == 0)
            throw new ArgumentException("背景色需为 #rrggbb");
        return color.Length == 0 ? ClearModel(id) : WriteModel(id, color);
    }

    private BackgroundState WriteModel(string id, string color)
    {
        lock (_gate)
        {
            AtomicFile.WriteJson(ModelPath(id), new { color });
        }
        _log?.Invoke("saved model background " + id + " " + color);
        return Resolve(id);
    }

    public BackgroundState ClearModel(string id)
    {
        lock (_gate)
        {
            var path = ModelPath(id);
            if (File.Exists(path)) File.Delete(path);
        }
        _log?.Invoke("cleared model background " + id);
        return Resolve(id);
    }
}
