using System.Text;
using System.Text.Json;
using ModelBrowser.Services;

namespace ModelBrowser;

/// <summary>Machine-local preferences stored outside the data folder.</summary>
public sealed class AppSettings
{
    public string DataDir { get; set; } = "";
    public string PythonPath { get; set; } = "";
    public string BrowserPath { get; set; } = "";
    public int HairDensity { get; set; } = 10;
    public int HairPoints { get; set; } = 48;
    public bool SmoothEdges { get; set; } = true;
    public double HairWidth { get; set; } = 0;
    /// <summary>Max synthetic hair bone chains (bundles) per hair system.</summary>
    public int HairChainsMax { get; set; } = 48;
    /// <summary>Joints (bones) per synthetic hair chain.</summary>
    public int HairBonesPerChain { get; set; } = 12;
    public int MaxTexSize { get; set; } = 2048;
    public bool MirrorX { get; set; } = true;
    public bool TexFlip { get; set; } = true;
    public int ConvertIdleTimeoutSec { get; set; } = 300;
    public int ConvertMaxTimeoutSec { get; set; } = 900;
    /// <summary>Default viewer background "#rrggbb"; empty = built-in dark gradient.</summary>
    public string ViewerBackground { get; set; } = "";

    public AppSettings Clone() => (AppSettings)MemberwiseClone();
}

/// <summary>
/// Loads/saves %LOCALAPPDATA%\ModelBrowser\settings.json (override with
/// MODELBROWSER_SETTINGS for isolated tests). Corrupt files fall back to defaults.
/// </summary>
public static class AppSettingsStore
{
    private static readonly object Gate = new();
    private static AppSettings? _current;

    public static string FilePath()
    {
        var over = Environment.GetEnvironmentVariable("MODELBROWSER_SETTINGS");
        if (!string.IsNullOrWhiteSpace(over)) return Path.GetFullPath(over.Trim().Trim('"'));
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        return Path.Combine(local, "ModelBrowser", "settings.json");
    }

    public static AppSettings Current
    {
        get { lock (Gate) { return (_current ??= LoadUnlocked()).Clone(); } }
    }

    public static AppSettings Load()
    {
        lock (Gate)
        {
            _current = LoadUnlocked();
            return _current.Clone();
        }
    }

    private static AppSettings LoadUnlocked()
    {
        try
        {
            var path = FilePath();
            if (!File.Exists(path)) return new AppSettings();
            var json = File.ReadAllText(path, Encoding.UTF8);
            var s = JsonSerializer.Deserialize<AppSettings>(json, AtomicFile.JsonRead);
            return s == null ? new AppSettings() : Sanitize(s);
        }
        catch
        {
            return new AppSettings();
        }
    }

    public static AppSettings Sanitize(AppSettings s)
    {
        s.DataDir = (s.DataDir ?? "").Trim();
        s.PythonPath = (s.PythonPath ?? "").Trim().Trim('"');
        s.BrowserPath = (s.BrowserPath ?? "").Trim().Trim('"');
        if (s.HairDensity <= 0) s.HairDensity = 10;
        s.HairDensity = Math.Clamp(s.HairDensity, 1, 40);
        if (s.HairPoints <= 0) s.HairPoints = 48;
        s.HairPoints = Math.Clamp(s.HairPoints, 4, 96);
        if (double.IsNaN(s.HairWidth) || s.HairWidth < 0) s.HairWidth = 0;
        s.HairWidth = Math.Min(s.HairWidth, 5);
        if (s.HairChainsMax <= 0) s.HairChainsMax = 48;
        s.HairChainsMax = Math.Clamp(s.HairChainsMax, 8, 192);
        if (s.HairBonesPerChain <= 0) s.HairBonesPerChain = 12;
        s.HairBonesPerChain = Math.Clamp(s.HairBonesPerChain, 4, 32);
        if (s.MaxTexSize <= 0) s.MaxTexSize = 2048;
        s.MaxTexSize = Math.Clamp(s.MaxTexSize, 256, 8192);
        if (s.ConvertIdleTimeoutSec <= 0) s.ConvertIdleTimeoutSec = 300;
        s.ConvertIdleTimeoutSec = Math.Clamp(s.ConvertIdleTimeoutSec, 10, 3600);
        if (s.ConvertMaxTimeoutSec <= 0) s.ConvertMaxTimeoutSec = 900;
        s.ConvertMaxTimeoutSec = Math.Clamp(s.ConvertMaxTimeoutSec, 30, 7200);
        if (s.ConvertMaxTimeoutSec < s.ConvertIdleTimeoutSec) s.ConvertMaxTimeoutSec = s.ConvertIdleTimeoutSec;
        var bg = (s.ViewerBackground ?? "").Trim();
        s.ViewerBackground = System.Text.RegularExpressions.Regex.IsMatch(bg, "^#[0-9a-fA-F]{6}$")
            ? bg.ToLowerInvariant() : "";
        return s;
    }

    public static AppSettings Save(AppSettings next)
    {
        lock (Gate)
        {
            var clean = Sanitize(next);
            AtomicFile.WriteJson(FilePath(), clean);
            _current = clean;
            return clean.Clone();
        }
    }
}
