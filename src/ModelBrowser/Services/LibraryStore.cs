using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace ModelBrowser.Services;

public sealed class GlbInfo
{
    public string File { get; set; } = "model.glb";
    public long Bytes { get; set; }
    public string? Sha256 { get; set; }
    public long Vertices { get; set; }
    public long Triangles { get; set; }
    public int Meshes { get; set; }
    public int Materials { get; set; }
}

public sealed class ThumbInfo
{
    public string File { get; set; } = "thumbnail.png";
    public int Width { get; set; }
    public int Height { get; set; }
    public DateTimeOffset? GeneratedAt { get; set; }
}

/// <summary>model.json on disk, one per model folder.</summary>
public sealed class ModelRecord
{
    public int Version { get; set; } = 1;
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string SourceType { get; set; } = "glb";
    public string SourceFile { get; set; } = "";
    public DateTimeOffset ImportedAt { get; set; }
    public GlbInfo? Glb { get; set; }
    public ThumbInfo? Thumbnail { get; set; }
}

/// <summary>Record plus values derived from what is actually on disk.</summary>
public sealed class ModelSummary
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string SourceType { get; set; } = "glb";
    public string SourceFile { get; set; } = "";
    public DateTimeOffset ImportedAt { get; set; }
    public GlbInfo? Glb { get; set; }
    public ThumbInfo? Thumbnail { get; set; }
    public bool HasThumbnail { get; set; }
    public long ThumbVersion { get; set; }
    public bool HasModelLighting { get; set; }
}

public sealed class LibraryStore
{
    private static readonly Regex IdRx = new(@"^\d{8}-\d{6}-[0-9a-f]{4}$", RegexOptions.Compiled);
    private readonly object _gate = new();
    private readonly Action<string>? _log;

    public string DataRoot { get; }
    public string ModelsRoot { get; }
    public string ConfigRoot { get; }

    public LibraryStore(string dataRoot, Action<string>? log = null)
    {
        DataRoot = Path.GetFullPath(dataRoot);
        ModelsRoot = Path.Combine(DataRoot, "models");
        ConfigRoot = Path.Combine(DataRoot, "config");
        _log = log;
        Directory.CreateDirectory(ModelsRoot);
        Directory.CreateDirectory(ConfigRoot);
    }

    public static bool IsValidId(string? id) => !string.IsNullOrEmpty(id) && IdRx.IsMatch(id);

    public string GetModelDir(string id) => Path.Combine(ModelsRoot, id);
    public string GetGlbPath(string id) => Path.Combine(ModelsRoot, id, "model.glb");
    public string GetThumbPath(string id) => Path.Combine(ModelsRoot, id, "thumbnail.png");
    public string GetLightingPath(string id) => Path.Combine(ModelsRoot, id, "lighting.json");

    public ModelRecord? ReadRecord(string id)
    {
        if (!IsValidId(id)) return null;
        var path = Path.Combine(GetModelDir(id), "model.json");
        if (!File.Exists(path)) return null;
        try
        {
            return JsonSerializer.Deserialize<ModelRecord>(File.ReadAllText(path, Encoding.UTF8), AtomicFile.JsonRead);
        }
        catch (Exception ex)
        {
            _log?.Invoke("read model.json failed " + id + ": " + ex.Message);
            return null;
        }
    }

    public void WriteRecord(ModelRecord rec)
    {
        lock (_gate)
        {
            AtomicFile.WriteJson(Path.Combine(GetModelDir(rec.Id), "model.json"), rec);
        }
    }

    public ModelSummary? GetSummary(string id)
    {
        if (!IsValidId(id)) return null;
        return BuildSummary(GetModelDir(id));
    }

    public List<ModelSummary> ListAll()
    {
        var list = new List<ModelSummary>();
        if (!Directory.Exists(ModelsRoot)) return list;
        foreach (var dir in Directory.EnumerateDirectories(ModelsRoot))
        {
            var id = Path.GetFileName(dir);
            if (!IdRx.IsMatch(id)) continue;
            var summary = BuildSummary(dir);
            if (summary != null) list.Add(summary);
        }
        return list;
    }

    /// <summary>Rename a model; throws ArgumentException for invalid names.</summary>
    public ModelSummary? Rename(string id, string? rawName)
    {
        if (!IsValidId(id)) return null;
        var name = (rawName ?? "").Trim();
        if (name.Length == 0 || name.Length > 120)
            throw new ArgumentException("名称长度需在 1~120 个字符之间");
        if (name.Any(char.IsControl))
            throw new ArgumentException("名称包含控制字符");
        lock (_gate)
        {
            var rec = ReadRecord(id);
            if (rec == null) return null;
            rec.Name = name;
            WriteRecord(rec);
        }
        return GetSummary(id);
    }

    private ModelSummary? BuildSummary(string dir)
    {
        var id = Path.GetFileName(dir);
        var recPath = Path.Combine(dir, "model.json");
        var glbPath = Path.Combine(dir, "model.glb");
        try
        {
            if (!File.Exists(recPath) || !File.Exists(glbPath))
            {
                _log?.Invoke("skip model dir (missing model.json or model.glb): " + id);
                return null;
            }
            var rec = JsonSerializer.Deserialize<ModelRecord>(
                File.ReadAllText(recPath, Encoding.UTF8), AtomicFile.JsonRead);
            if (rec == null) return null;

            var glbLen = new FileInfo(glbPath).Length;
            var glb = new GlbInfo
            {
                File = string.IsNullOrWhiteSpace(rec.Glb?.File) ? "model.glb" : rec.Glb!.File!,
                Bytes = glbLen,
                Sha256 = rec.Glb?.Sha256,
                Vertices = rec.Glb?.Vertices ?? 0,
                Triangles = rec.Glb?.Triangles ?? 0,
                Meshes = rec.Glb?.Meshes ?? 0,
                Materials = rec.Glb?.Materials ?? 0,
            };

            var thumbPath = Path.Combine(dir, "thumbnail.png");
            var hasThumb = false;
            long thumbVersion = 0;
            if (File.Exists(thumbPath))
            {
                var ti = new FileInfo(thumbPath);
                hasThumb = ti.Length > 0;
                thumbVersion = new DateTimeOffset(ti.LastWriteTimeUtc).ToUnixTimeMilliseconds();
            }

            return new ModelSummary
            {
                Id = id,
                Name = string.IsNullOrWhiteSpace(rec.Name) ? id : rec.Name,
                SourceType = string.Equals(rec.SourceType, "p2c", StringComparison.OrdinalIgnoreCase) ? "p2c" : "glb",
                SourceFile = rec.SourceFile ?? "",
                ImportedAt = rec.ImportedAt,
                Glb = glb,
                Thumbnail = rec.Thumbnail,
                HasThumbnail = hasThumb,
                ThumbVersion = thumbVersion,
                HasModelLighting = File.Exists(Path.Combine(dir, "lighting.json")),
            };
        }
        catch (Exception ex)
        {
            _log?.Invoke("skip invalid model " + id + ": " + ex.Message);
            return null;
        }
    }
}
