using System.Buffers.Binary;
using System.Text.Json;

namespace ModelBrowser.Services;

/// <summary>One body-bone animation clip published by a library model.</summary>
public sealed class MotionClipInfo
{
    public string ModelId { get; set; } = "";
    public string ModelName { get; set; } = "";
    public int Index { get; set; }
    public string Name { get; set; } = "";
    public double Duration { get; set; }
    public int Frames { get; set; }
}

/// <summary>Typed body-bone motion read from a legacy model GLB animation.</summary>
public sealed class GlbMotionData
{
    public string Name { get; set; } = "";
    public float[] Times { get; set; } = Array.Empty<float>();
    public float[] RestHip { get; set; } = new float[3];
    public float[] HipPos { get; set; } = Array.Empty<float>();
    public Dictionary<string, float[]> Rotations { get; set; } = new(StringComparer.Ordinal);
    /// <summary>Bind-pose world rotation of each recorded source bone (4 floats, x y z w).
    /// Retargeting applies animation rotations relative to this so the target keeps its own bind pose.</summary>
    public Dictionary<string, float[]> RestRotations { get; set; } = new(StringComparer.Ordinal);
}

/// <summary>
/// Reads body-bone animations out of already imported old-format CUA GLBs so
/// the viewer can retarget them onto another old-format CUA model. Only the
/// JSON chunk plus the small rotation/translation accessors are read (never
/// the whole multi-hundred-MB GLB).
/// </summary>
public sealed class GlbMotionStore
{
    private static readonly HashSet<string> CenterBones = new(StringComparer.Ordinal)
    {
        "hip", "pelvis", "abdomen", "abdomen2", "chest", "neck", "head",
    };

    private static readonly string[] LimbSuffixes =
    {
        "Collar", "Shldr", "ForeArm", "Hand", "Thigh", "Shin", "Foot", "Toe",
        "Thumb1", "Thumb2", "Thumb3", "Index1", "Index2", "Index3",
        "Mid1", "Mid2", "Mid3", "Ring1", "Ring2", "Ring3",
        "Pinky1", "Pinky2", "Pinky3", "Carpal1", "Carpal2",
        "BigToe", "SmallToe1", "SmallToe2", "SmallToe3", "SmallToe4",
    };

    private static readonly HashSet<string> LimbBones = BuildLimbSet();
    private static readonly string[] RecordedBones = BuildRecordedList();

    private const uint GlbMagic = 0x46546C67;
    private const uint ChunkJson = 0x4E4F534A;
    private const uint ChunkBin = 0x004E4942;
    private const int MaxJsonBytes = 64 * 1024 * 1024;

    private sealed class CacheEntry
    {
        public long Length;
        public DateTime LastWriteUtc;
        public List<MotionClipInfo> Clips = new();
    }

    private readonly LibraryStore _library;
    private readonly object _gate = new();
    private readonly Dictionary<string, CacheEntry> _cache = new(StringComparer.Ordinal);

    public GlbMotionStore(LibraryStore library)
    {
        _library = library;
    }

    private static HashSet<string> BuildLimbSet()
    {
        var set = new HashSet<string>(StringComparer.Ordinal);
        foreach (var s in LimbSuffixes) set.Add(s);
        return set;
    }

    private static string[] BuildRecordedList()
    {
        var list = new List<string>(CenterBones);
        foreach (var s in LimbSuffixes)
        {
            list.Add("l" + s);
            list.Add("r" + s);
        }
        return list.ToArray();
    }

    private static bool IsRecordedBone(string name)
    {
        if (CenterBones.Contains(name)) return true;
        return name.Length > 1 && (name[0] == 'l' || name[0] == 'r') && LimbBones.Contains(name[1..]);
    }

    // ---------------------------------------------------------------- list --

    public List<MotionClipInfo> ListAll()
    {
        var result = new List<MotionClipInfo>();
        List<ModelSummary> models;
        try { models = _library.ListAll(); }
        catch { return result; }
        foreach (var m in models)
        {
            if (!LibraryStore.IsValidId(m.Id)) continue;
            if (!string.Equals(m.SourceType, "p2c", StringComparison.OrdinalIgnoreCase)) continue;
            var path = _library.GetGlbPath(m.Id);
            if (!File.Exists(path)) continue;
            try
            {
                var headers = GetHeaders(m.Id, path);
                foreach (var h in headers)
                {
                    h.ModelName = m.Name;
                    result.Add(h);
                }
            }
            catch
            {
                // Broken or foreign GLBs simply contribute no motions.
            }
        }
        result.Sort((a, b) =>
        {
            var c = string.Compare(a.ModelName, b.ModelName, StringComparison.OrdinalIgnoreCase);
            if (c != 0) return c;
            c = string.Compare(a.Name, b.Name, StringComparison.OrdinalIgnoreCase);
            return c != 0 ? c : a.Index.CompareTo(b.Index);
        });
        return result;
    }

    public List<MotionClipInfo> ListForModel(string modelId, string modelName)
    {
        var result = new List<MotionClipInfo>();
        if (!LibraryStore.IsValidId(modelId)) return result;
        var path = _library.GetGlbPath(modelId);
        if (!File.Exists(path)) return result;
        try
        {
            foreach (var h in GetHeaders(modelId, path))
            {
                h.ModelName = modelName;
                result.Add(h);
            }
        }
        catch
        {
            // foreign/broken GLBs contribute no motions
        }
        return result;
    }

    private List<MotionClipInfo> GetHeaders(string modelId, string path)
    {
        var fi = new FileInfo(path);
        lock (_gate)
        {
            if (_cache.TryGetValue(modelId, out var hit) &&
                hit.Length == fi.Length && hit.LastWriteUtc == fi.LastWriteTimeUtc)
            {
                return hit.Clips;
            }
        }

        var (json, _) = ReadGlbChunks(path);
        var clips = new List<MotionClipInfo>();
        using (var doc = JsonDocument.Parse(json))
        {
            var root = doc.RootElement;
            if (root.ValueKind == JsonValueKind.Object &&
                root.TryGetProperty("animations", out var anims) && anims.ValueKind == JsonValueKind.Array)
            {
                var idx = 0;
                foreach (var anim in anims.EnumerateArray())
                {
                    if (anim.ValueKind != JsonValueKind.Object) { idx++; continue; }
                    var name = "动作 " + (idx + 1);
                    if (anim.TryGetProperty("name", out var ne) && ne.ValueKind == JsonValueKind.String)
                    {
                        var s = (ne.GetString() ?? "").Trim();
                        if (s.Length > 0) name = s;
                    }
                    int frames = 0;
                    double duration = 0;
                    var inputAcc = FirstSamplerInput(root, anim);
                    if (inputAcc >= 0) ReadAccessorSummary(root, inputAcc, out frames, out duration);
                    if (frames > 0)
                    {
                        clips.Add(new MotionClipInfo
                        {
                            ModelId = modelId,
                            Index = idx,
                            Name = name,
                            Frames = frames,
                            Duration = duration,
                        });
                    }
                    idx++;
                }
            }
        }
        lock (_gate)
        {
            _cache[modelId] = new CacheEntry
            {
                Length = fi.Length,
                LastWriteUtc = fi.LastWriteTimeUtc,
                Clips = clips,
            };
        }
        return clips;
    }

    private static int FirstSamplerInput(JsonElement root, JsonElement anim)
    {
        if (!anim.TryGetProperty("samplers", out var samplers) || samplers.ValueKind != JsonValueKind.Array)
            return -1;
        if (!anim.TryGetProperty("channels", out var channels) || channels.ValueKind != JsonValueKind.Array)
            return -1;
        foreach (var ch in channels.EnumerateArray())
        {
            if (ch.ValueKind != JsonValueKind.Object) continue;
            if (!ch.TryGetProperty("sampler", out var se) || !se.TryGetInt32(out var si)) continue;
            if (si < 0 || si >= samplers.GetArrayLength()) continue;
            var sp = samplers[si];
            if (sp.ValueKind == JsonValueKind.Object &&
                sp.TryGetProperty("input", out var ie) && ie.TryGetInt32(out var acc))
                return acc;
        }
        return -1;
    }

    private static void ReadAccessorSummary(JsonElement root, int idx, out int count, out double duration)
    {
        count = 0;
        duration = 0;
        if (!root.TryGetProperty("accessors", out var accs) || accs.ValueKind != JsonValueKind.Array) return;
        if (idx < 0 || idx >= accs.GetArrayLength()) return;
        var a = accs[idx];
        if (a.ValueKind != JsonValueKind.Object) return;
        if (a.TryGetProperty("count", out var ce) && ce.TryGetInt32(out var c)) count = Math.Max(0, c);
        if (a.TryGetProperty("max", out var me) && me.ValueKind == JsonValueKind.Array && me.GetArrayLength() > 0)
        {
            var v = me[0];
            if (v.ValueKind == JsonValueKind.Number) v.TryGetDouble(out duration);
        }
    }

    // -------------------------------------------------------------- motion --

    public object GetMotionData(string modelId, int index)
    {
        var d = ReadMotion(modelId, index);
        var bones = new Dictionary<string, object>(StringComparer.Ordinal);
        foreach (var bn in RecordedBones)
        {
            if (!d.Rotations.TryGetValue(bn, out var q)) continue;
            var entry = new Dictionary<string, object>(StringComparer.Ordinal) { ["rot"] = q };
            if (d.RestRotations.TryGetValue(bn, out var rq)) entry["rest"] = rq;
            if (bn == "hip") entry["pos"] = d.HipPos;
            bones[bn] = entry;
        }
        return new
        {
            name = d.Name,
            times = d.Times,
            restHip = d.RestHip,
            bones,
        };
    }

    public GlbMotionData ReadMotion(string modelId, int index)
    {
        var summary = _library.GetSummary(modelId);
        if (summary == null) throw new KeyNotFoundException("模型不存在");
        var path = _library.GetGlbPath(modelId);
        if (!File.Exists(path)) throw new FileNotFoundException("模型文件不存在");

        var (json, binOffset) = ReadGlbChunks(path);
        using var doc = JsonDocument.Parse(json);
        var root = doc.RootElement;
        if (!root.TryGetProperty("animations", out var anims) || anims.ValueKind != JsonValueKind.Array ||
            index < 0 || index >= anims.GetArrayLength())
            throw new ArgumentException("动作不存在");

        var anim = anims[index];
        var name = "动作 " + (index + 1);
        if (anim.TryGetProperty("name", out var ne) && ne.ValueKind == JsonValueKind.String)
        {
            var s = (ne.GetString() ?? "").Trim();
            if (s.Length > 0) name = s;
        }

        if (!root.TryGetProperty("nodes", out var nodesEl) || nodesEl.ValueKind != JsonValueKind.Array)
            throw new InvalidDataException("GLB 缺少节点");
        var nodeNames = new string?[nodesEl.GetArrayLength()];
        var hipRest = new float[] { 0f, 0f, 0f };
        var nodeRest = new Dictionary<string, float[]>(StringComparer.Ordinal);
        {
            var ni = 0;
            foreach (var n in nodesEl.EnumerateArray())
            {
                if (n.ValueKind == JsonValueKind.Object)
                {
                    if (n.TryGetProperty("name", out var ne2) && ne2.ValueKind == JsonValueKind.String)
                        nodeNames[ni] = ne2.GetString();
                    if (nodeNames[ni] == "hip" && n.TryGetProperty("translation", out var te) &&
                        te.ValueKind == JsonValueKind.Array && te.GetArrayLength() == 3)
                    {
                        for (var k = 0; k < 3; k++)
                        {
                            if (te[k].ValueKind == JsonValueKind.Number) te[k].TryGetSingle(out hipRest[k]);
                        }
                    }
                    if (!string.IsNullOrEmpty(nodeNames[ni]) && IsRecordedBone(nodeNames[ni]!))
                    {
                        var rot = new float[] { 0f, 0f, 0f, 1f };
                        if (n.TryGetProperty("rotation", out var re) && re.ValueKind == JsonValueKind.Array &&
                            re.GetArrayLength() == 4)
                        {
                            for (var k = 0; k < 4; k++)
                            {
                                if (re[k].ValueKind == JsonValueKind.Number)
                                {
                                    re[k].TryGetSingle(out rot[k]);
                                }
                                else
                                {
                                    rot[k] = k == 3 ? 1f : 0f;
                                }
                            }
                        }
                        nodeRest[nodeNames[ni]!] = rot;
                    }
                }
                ni++;
            }
        }

        if (!anim.TryGetProperty("samplers", out var samplers) || samplers.ValueKind != JsonValueKind.Array)
            throw new InvalidDataException("动作缺少采样器");
        if (!anim.TryGetProperty("channels", out var channels) || channels.ValueKind != JsonValueKind.Array)
            throw new InvalidDataException("动作缺少通道");

        var rotSampler = new Dictionary<string, int>(StringComparer.Ordinal);
        var hipPosSampler = -1;
        foreach (var ch in channels.EnumerateArray())
        {
            if (ch.ValueKind != JsonValueKind.Object) continue;
            if (!ch.TryGetProperty("sampler", out var se) || !se.TryGetInt32(out var si)) continue;
            if (!ch.TryGetProperty("target", out var tg) || tg.ValueKind != JsonValueKind.Object) continue;
            if (!tg.TryGetProperty("node", out var nde) || !nde.TryGetInt32(out var ni)) continue;
            if (ni < 0 || ni >= nodeNames.Length) continue;
            var bn = nodeNames[ni];
            if (string.IsNullOrEmpty(bn)) continue;
            var pathName = "";
            if (tg.TryGetProperty("path", out var pe) && pe.ValueKind == JsonValueKind.String)
                pathName = pe.GetString() ?? "";
            if (pathName == "rotation" && IsRecordedBone(bn!)) rotSampler[bn!] = si;
            else if (pathName == "translation" && bn == "hip") hipPosSampler = si;
        }

        if (hipPosSampler < 0)
            throw new ArgumentException("该动作不是旧格式 CUA 身体骨骼动作（缺少 hip 位移）");
        foreach (var bn in RecordedBones)
        {
            if (!rotSampler.ContainsKey(bn))
                throw new ArgumentException("该动作不是旧格式 CUA 身体骨骼动作（缺少骨骼 " + bn + "）");
        }

        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        var samplerCount = samplers.GetArrayLength();
        JsonElement GetSampler(int samplerIndex)
        {
            if (samplerIndex < 0 || samplerIndex >= samplerCount)
                throw new InvalidDataException("动作采样器序号无效");
            return samplers[samplerIndex];
        }
        float[] ReadSamplerTimes(int samplerIndex)
        {
            var sp = GetSampler(samplerIndex);
            if (!sp.TryGetProperty("input", out var inEl) || !inEl.TryGetInt32(out var inIdx))
                throw new InvalidDataException("采样器缺少输入");
            return ReadAccessorFloats(fs, root, inIdx, binOffset, 1);
        }
        float[] ReadSampler(int samplerIndex, int comps)
        {
            return ReadAccessorArray(fs, root, GetSampler(samplerIndex), binOffset, comps);
        }

        var times = ReadSamplerTimes(hipPosSampler);
        var frames = times.Length;
        if (frames < 1) throw new ArgumentException("动作没有可用的采样帧");
        var hipPos = ReadSampler(hipPosSampler, 3);
        if (hipPos.Length != frames * 3) throw new ArgumentException("hip 位移数据不完整");

        var rots = new Dictionary<string, float[]>(StringComparer.Ordinal);
        foreach (var bn in RecordedBones)
        {
            var q = ReadSampler(rotSampler[bn], 4);
            if (q.Length != frames * 4)
                throw new ArgumentException("骨骼 " + bn + " 的旋转数据帧数不一致");
            rots[bn] = q;
        }

        return new GlbMotionData
        {
            Name = name,
            Times = times,
            RestHip = hipRest,
            HipPos = hipPos,
            Rotations = rots,
            RestRotations = nodeRest,
        };
    }

    // --------------------------------------------------------- GLB reading --

    private static (byte[] Json, long BinOffset) ReadGlbChunks(string path)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read,
            64 * 1024, FileOptions.SequentialScan);
        if (fs.Length < 20) throw new InvalidDataException("文件太小，不是有效的 GLB");
        Span<byte> head = stackalloc byte[12];
        fs.ReadExactly(head);
        if (BinaryPrimitives.ReadUInt32LittleEndian(head) != GlbMagic)
            throw new InvalidDataException("文件头不是 GLB");
        if (BinaryPrimitives.ReadUInt32LittleEndian(head[4..]) != 2)
            throw new InvalidDataException("只支持 glTF 2.0");
        Span<byte> chunk = stackalloc byte[8];
        fs.ReadExactly(chunk);
        var jsonLen = BinaryPrimitives.ReadUInt32LittleEndian(chunk);
        if (BinaryPrimitives.ReadUInt32LittleEndian(chunk[4..]) != ChunkJson)
            throw new InvalidDataException("GLB 首块不是 JSON");
        if (jsonLen == 0 || jsonLen > MaxJsonBytes || jsonLen > fs.Length - 20)
            throw new InvalidDataException("GLB JSON 块长度异常");
        var json = new byte[jsonLen];
        fs.ReadExactly(json);
        if (fs.Position + 8 > fs.Length) throw new InvalidDataException("GLB 缺少 BIN 块");
        fs.ReadExactly(chunk);
        var binLen = BinaryPrimitives.ReadUInt32LittleEndian(chunk);
        if (BinaryPrimitives.ReadUInt32LittleEndian(chunk[4..]) != ChunkBin)
            throw new InvalidDataException("GLB 第二个块不是 BIN");
        var binOffset = fs.Position;
        if (binOffset + binLen > fs.Length) throw new InvalidDataException("GLB BIN 块被截断");
        return (json, binOffset);
    }

    private static float[] ReadAccessorArray(FileStream fs, JsonElement root, JsonElement sampler,
        long binOffset, int expectedComps)
    {
        if (!sampler.TryGetProperty("input", out var inEl) || !inEl.TryGetInt32(out var inIdx))
            throw new InvalidDataException("采样器缺少输入");
        var count = 0;
        if (root.TryGetProperty("accessors", out var accs))
        {
            if (inIdx < 0 || inIdx >= accs.GetArrayLength()) throw new InvalidDataException("输入访问器无效");
            var ia = accs[inIdx];
            if (ia.TryGetProperty("count", out var ce) && ce.TryGetInt32(out var c)) count = c;
        }
        if (count <= 0) throw new InvalidDataException("采样器没有帧");
        if (!sampler.TryGetProperty("output", out var outEl) || !outEl.TryGetInt32(out var outIdx))
            throw new InvalidDataException("采样器缺少输出");
        var interpolation = "LINEAR";
        if (sampler.TryGetProperty("interpolation", out var ie) && ie.ValueKind == JsonValueKind.String)
            interpolation = ie.GetString() ?? "LINEAR";
        if (interpolation != "LINEAR" && interpolation != "STEP")
            throw new ArgumentException("不支持的动作插值方式：" + interpolation);
        return ReadAccessorFloats(fs, root, outIdx, binOffset, expectedComps, count);
    }

    private static float[] ReadAccessorFloats(FileStream fs, JsonElement root, int accIdx,
        long binOffset, int expectedComps, int expectedCount = 0)
    {
        if (!root.TryGetProperty("accessors", out var accs) || accs.ValueKind != JsonValueKind.Array ||
            accIdx < 0 || accIdx >= accs.GetArrayLength())
            throw new InvalidDataException("访问器无效");
        var a = accs[accIdx];
        if (!a.TryGetProperty("componentType", out var cte) || !cte.TryGetInt32(out var ct) || ct != 5126)
            throw new InvalidDataException("不支持的访问器分量类型");
        if (!a.TryGetProperty("count", out var ce) || !ce.TryGetInt32(out var count) || count <= 0)
            throw new InvalidDataException("访问器计数无效");
        if (expectedCount > 0 && count != expectedCount)
            throw new ArgumentException("动作各通道帧数不一致");
        var comps = expectedComps;
        if (a.TryGetProperty("type", out var te) && te.ValueKind == JsonValueKind.String)
        {
            var t = te.GetString();
            var tc = t switch { "SCALAR" => 1, "VEC2" => 2, "VEC3" => 3, "VEC4" => 4, _ => 0 };
            if (tc == 0 || tc != comps) throw new InvalidDataException("访问器类型不匹配");
        }
        if (!a.TryGetProperty("bufferView", out var bve) || !bve.TryGetInt32(out var bvIdx))
            throw new InvalidDataException("访问器缺少 bufferView");
        if (!root.TryGetProperty("bufferViews", out var bvs) || bvs.ValueKind != JsonValueKind.Array ||
            bvIdx < 0 || bvIdx >= bvs.GetArrayLength())
            throw new InvalidDataException("bufferView 无效");
        var bv = bvs[bvIdx];
        long viewOffset = 0;
        if (bv.TryGetProperty("byteOffset", out var voe) && voe.TryGetInt64(out var vo)) viewOffset = vo;
        int stride = 0;
        if (bv.TryGetProperty("byteStride", out var bse) && bse.TryGetInt32(out var bs)) stride = bs;
        long accOffset = 0;
        if (a.TryGetProperty("byteOffset", out var aoe) && aoe.TryGetInt64(out var ao)) accOffset = ao;

        var elemBytes = comps * 4;
        var strideEff = stride > 0 ? stride : elemBytes;
        if (strideEff < elemBytes) throw new InvalidDataException("bufferView 步长无效");
        var baseOffset = binOffset + viewOffset + accOffset;
        var lastByte = baseOffset + (long)(count - 1) * strideEff + elemBytes;
        if (baseOffset < binOffset || lastByte > fs.Length) throw new InvalidDataException("访问器超出数据范围");

        var result = new float[count * comps];
        if (strideEff == elemBytes)
        {
            var total = count * elemBytes;
            var buf = new byte[total];
            fs.Seek(baseOffset, SeekOrigin.Begin);
            fs.ReadExactly(buf);
            for (var i = 0; i < result.Length; i++)
                result[i] = BinaryPrimitives.ReadSingleLittleEndian(buf.AsSpan(i * 4, 4));
        }
        else
        {
            var elem = new byte[elemBytes];
            for (var i = 0; i < count; i++)
            {
                fs.Seek(baseOffset + (long)i * strideEff, SeekOrigin.Begin);
                fs.ReadExactly(elem);
                for (var k = 0; k < comps; k++)
                    result[i * comps + k] = BinaryPrimitives.ReadSingleLittleEndian(elem.AsSpan(k * 4, 4));
            }
        }
        return result;
    }
}
