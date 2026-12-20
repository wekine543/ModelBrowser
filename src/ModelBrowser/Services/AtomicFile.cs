using System.Text;
using System.Text.Json;

namespace ModelBrowser.Services;

/// <summary>
/// JSON helpers shared by the stores. Writes go to a sibling .tmp file first
/// and are moved over the target so a crash never leaves a half-written JSON.
/// </summary>
internal static class AtomicFile
{
    public static readonly JsonSerializerOptions JsonWrite = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        WriteIndented = true,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    public static readonly JsonSerializerOptions JsonRead = new()
    {
        PropertyNameCaseInsensitive = true,
        ReadCommentHandling = JsonCommentHandling.Skip,
        AllowTrailingCommas = true,
    };

    public static void WriteAllText(string path, string text)
    {
        var dir = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        var tmp = path + ".tmp";
        File.WriteAllText(tmp, text, new UTF8Encoding(false));
        File.Move(tmp, path, overwrite: true);
    }

    public static void WriteJson<T>(string path, T value)
    {
        WriteAllText(path, JsonSerializer.Serialize(value, JsonWrite));
    }
}
