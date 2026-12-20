using System.Buffers.Binary;
using System.Text.Json;

namespace ModelBrowser.Services;

public sealed record GlbStats(long Vertices, long Triangles, int Meshes, int Materials);

/// <summary>
/// Reads the JSON chunk of a GLB container to collect library statistics.
/// Only the header and JSON chunk are read; the binary chunk is never loaded.
/// </summary>
public static class GlbInspector
{
    private const uint GlbMagic = 0x46546C67;   // "glTF"
    private const uint ChunkJson = 0x4E4F534A;  // "JSON"
    private const int MaxJsonBytes = 64 * 1024 * 1024;

    public static GlbStats Inspect(string path)
    {
        var json = ReadJsonChunk(path);

        try
        {
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
                throw new InvalidDataException("GLB 的 JSON 块不是对象");

            var accCounts = new List<int>();
            if (root.TryGetProperty("accessors", out var accs) && accs.ValueKind == JsonValueKind.Array)
            {
                foreach (var a in accs.EnumerateArray())
                {
                    var n = 0;
                    if (a.ValueKind == JsonValueKind.Object &&
                        a.TryGetProperty("count", out var c) &&
                        c.ValueKind == JsonValueKind.Number && c.TryGetInt32(out var cn))
                    {
                        n = Math.Max(0, cn);
                    }
                    accCounts.Add(n);
                }
            }

            int AccessorCount(JsonElement idx)
            {
                if (idx.ValueKind != JsonValueKind.Number || !idx.TryGetInt32(out var i)) return 0;
                return i >= 0 && i < accCounts.Count ? accCounts[i] : 0;
            }

            var materials = 0;
            if (root.TryGetProperty("materials", out var mats) && mats.ValueKind == JsonValueKind.Array)
                materials = mats.GetArrayLength();

            var meshes = 0;
            long vertices = 0, triangles = 0;
            if (root.TryGetProperty("meshes", out var meshesEl) && meshesEl.ValueKind == JsonValueKind.Array)
            {
                meshes = meshesEl.GetArrayLength();
                foreach (var mesh in meshesEl.EnumerateArray())
                {
                    if (mesh.ValueKind != JsonValueKind.Object) continue;
                    if (!mesh.TryGetProperty("primitives", out var prims) || prims.ValueKind != JsonValueKind.Array)
                        continue;
                    foreach (var prim in prims.EnumerateArray())
                    {
                        if (prim.ValueKind != JsonValueKind.Object) continue;
                        var mode = 4; // TRIANGLES
                        if (prim.TryGetProperty("mode", out var modeEl) &&
                            modeEl.ValueKind == JsonValueKind.Number && modeEl.TryGetInt32(out var modeVal))
                            mode = modeVal;

                        var vertCount = 0;
                        if (prim.TryGetProperty("attributes", out var attrs) &&
                            attrs.ValueKind == JsonValueKind.Object &&
                            attrs.TryGetProperty("POSITION", out var posIdx))
                            vertCount = AccessorCount(posIdx);

                        var idxCount = -1;
                        if (prim.TryGetProperty("indices", out var idxEl))
                            idxCount = AccessorCount(idxEl);

                        vertices += vertCount;
                        var count = idxCount >= 0 ? idxCount : vertCount;
                        if (mode == 4) triangles += count / 3;
                        else if (mode == 5 || mode == 6) triangles += Math.Max(0, count - 2);
                    }
                }
            }

            if (meshes <= 0)
                throw new InvalidDataException("GLB 中没有网格（meshes）");

            return new GlbStats(vertices, triangles, meshes, materials);
        }
        catch (JsonException ex)
        {
            throw new InvalidDataException("GLB 的 JSON 块无法解析：" + ex.Message);
        }
    }

    /// <summary>Material names in the GLB, the same ids used for material overrides.</summary>
    public static List<string> ReadMaterialNames(string path)
    {
        var json = ReadJsonChunk(path);
        var names = new List<string>();
        try
        {
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return names;
            if (!root.TryGetProperty("materials", out var mats) || mats.ValueKind != JsonValueKind.Array)
                return names;
            foreach (var m in mats.EnumerateArray())
            {
                if (m.ValueKind != JsonValueKind.Object) continue;
                if (!m.TryGetProperty("name", out var nameEl) || nameEl.ValueKind != JsonValueKind.String)
                    continue;
                var s = (nameEl.GetString() ?? "").Trim();
                if (s.Length > 0) names.Add(s);
            }
            return names;
        }
        catch (JsonException ex)
        {
            throw new InvalidDataException("GLB 的 JSON 块无法解析：" + ex.Message);
        }
    }

    private static byte[] ReadJsonChunk(string path)
    {
        try
        {
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read,
                64 * 1024, FileOptions.SequentialScan);
            if (fs.Length < 20)
                throw new InvalidDataException("文件太小，不是有效的 GLB");
            Span<byte> head = stackalloc byte[12];
            fs.ReadExactly(head);
            var magic = BinaryPrimitives.ReadUInt32LittleEndian(head);
            var version = BinaryPrimitives.ReadUInt32LittleEndian(head[4..]);
            if (magic != GlbMagic)
                throw new InvalidDataException("文件头不是 glTF 二进制格式（GLB）");
            if (version != 2)
                throw new InvalidDataException("只支持 glTF 2.0（GLB v2），当前版本 " + version);
            Span<byte> chunk = stackalloc byte[8];
            fs.ReadExactly(chunk);
            var chunkLen = BinaryPrimitives.ReadUInt32LittleEndian(chunk);
            var chunkType = BinaryPrimitives.ReadUInt32LittleEndian(chunk[4..]);
            if (chunkType != ChunkJson)
                throw new InvalidDataException("GLB 首块不是 JSON 数据");
            if (chunkLen == 0 || chunkLen > MaxJsonBytes || chunkLen > fs.Length - 20)
                throw new InvalidDataException("GLB 的 JSON 块长度异常，文件可能已损坏");
            var json = new byte[chunkLen];
            fs.ReadExactly(json);
            return json;
        }
        catch (EndOfStreamException)
        {
            throw new InvalidDataException("文件不完整，读取 GLB 头部失败");
        }
    }
}
